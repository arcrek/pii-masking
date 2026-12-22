import { test, expect } from '@playwright/test'

const PNG_1X1 =
  'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII='

const DOC_ITEM = {
  document_id: 'doc-api-1',
  filename: 'ho-so-api-1.pdf',
  title: 'Hồ sơ API #1',
  status: 'ANALYZED',
  file_size_bytes: 2048,
  total_pages: 1,
  processed_pages: 1,
  created_at: '2026-12-06T10:00:00Z',
  job_id: 'job-api-1',
}

function makeReviewPayload(revisionNo = 1) {
  return {
    document_id: 'doc-api-1',
    title: 'Hồ sơ API #1',
    filename: 'ho-so-api-1.pdf',
    revision_no: revisionNo,
    revision_status: 'DRAFT',
    reviewed_pages: { '1': true },
    locked_revision: null,
    pages: [
      {
        page_number: 1,
        preview_url: PNG_1X1,
        visual_width: 595,
        visual_height: 842,
        rotation_deg: 0,
        classification: 'NATIVE',
        quality: 'OK',
        has_untrusted_ocr_layer: false,
        warnings: [],
      },
    ],
    regions: [
      {
        region_id: 'reg-api-1',
        page_number: 1,
        label: 'Họ tên 01',
        canonical_group: 'PERSON',
        status: 'PROPOSED',
        provenance: 'auto',
        source: 'model',
        score: 0.91,
        visual_rects: [[40, 80, 180, 110]],
      },
    ],
  }
}

async function setCsrfCookie(page, value = 'test-csrf') {
  await page.context().addCookies([
    { name: 'csrf_token', value, url: 'http://127.0.0.1:4176' },
  ])
}

async function mockAuthenticatedMe(
  page,
  user = { user_id: 'u-1', username: 'reviewer', role: 'reviewer', is_active: true },
) {
  await page.route('**/api/v1/auth/me', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(user),
    })
  })
}

function attachRuntimeWatches(page, expectedStatuses = []) {
  const pageErrors = []
  const unexpectedConsoleErrors = []
  const allowedPattern = expectedStatuses.length
    ? new RegExp(
        `Failed to load resource: the server responded with a status of (${expectedStatuses.join('|')})\\b`,
      )
    : null

  page.on('pageerror', (err) => pageErrors.push(err.message))
  page.on('console', (msg) => {
    if (msg.type() !== 'error') return
    const text = msg.text()
    if (allowedPattern && allowedPattern.test(text)) return
    unexpectedConsoleErrors.push(text)
  })
  return { pageErrors, unexpectedConsoleErrors }
}

test('401 Unauthorized clears PII state across Studio, Queue, DLP, Policy and shows login banner', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [401])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  await page.route('**/api/v1/documents', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ documents: [DOC_ITEM] }),
      })
      return
    }
    await route.abort()
  })

  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(makeReviewPayload(1)),
      })
      return
    }
    if (route.request().method() === 'PATCH') {
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'INTERNAL_SECRET_TRACE' }),
      })
      return
    }
    await route.abort()
  })

  await page.goto('/#studio')
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 1 / 1')
  await expect(page.locator('#studioSvg')).toBeVisible()

  await page.locator('#hideField').click()

  const banner = page.locator('#authExpiredBanner')
  await expect(banner).toBeVisible()
  await expect(banner).not.toContainText('INTERNAL_SECRET_TRACE')
  await expect(banner.locator('a[href="/login/"]')).toBeVisible()
  await expect(page.locator('#studioSvg')).toHaveCount(0)
  await expect(page.locator('#navCountQueue')).toHaveText('0')
  await expect(page.locator('#navCountPending')).toHaveText('0')

  for (const [nav, viewId] of [
    ['queue', '#view-queue'],
    ['dlp', '#view-dlp'],
    ['policy', '#view-policy'],
  ]) {
    await page.locator(`[data-nav="${nav}"]`).click()
    await expect(page.locator(viewId)).toHaveCount(0)
    await expect(banner).toBeVisible()
  }

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('403 Forbidden blocks missing CSRF client-side and surfaces server 403 when X-CSRF-Token is sent', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [403])
  await mockAuthenticatedMe(page)
  let patchCalls = 0
  let capturedCsrf = null

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [DOC_ITEM] }),
    })
  })

  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(makeReviewPayload(1)),
      })
      return
    }
    if (route.request().method() === 'PATCH') {
      patchCalls += 1
      capturedCsrf = route.request().headers()['x-csrf-token'] ?? null
      await route.fulfill({
        status: 403,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'Không có quyền chỉnh sửa.' }),
      })
      return
    }
    await route.abort()
  })

  await page.goto('/#studio')
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 1 / 1')

  // Missing csrf_token cookie: fail-closed before calling fetch
  await page.locator('#hideField').click()
  expect(patchCalls).toBe(0)
  await expect(page.locator('#studioErrorBanner')).toBeVisible()
  await expect(page.locator('#studioErrorBanner')).toContainText(/CSRF/i)

  // With csrf_token cookie: sends X-CSRF-Token header and shows server 403 message
  await setCsrfCookie(page, 'test-csrf')
  await page.locator('#hideField').click()
  await expect(page.locator('#studioErrorBanner')).toContainText('Không có quyền chỉnh sửa.')
  expect(patchCalls).toBe(1)
  expect(capturedCsrf).toBe('test-csrf')

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('409 Conflict shows reload banner and recovers to latest revision via #reloadLatestBtn', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [409])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)
  let currentRevision = 1

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [DOC_ITEM] }),
    })
  })

  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(makeReviewPayload(currentRevision)),
      })
      return
    }
    if (route.request().method() === 'PATCH') {
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'Phiên bản tài liệu đã bị thay đổi trên máy chủ.' }),
      })
      return
    }
    await route.abort()
  })

  await page.goto('/#studio')
  await expect(page.locator('#view-studio')).toContainText('Phiên bản nháp #1')

  await page.locator('#hideField').click()
  await expect(page.locator('#studioErrorBanner')).toBeVisible()
  await expect(page.locator('#reloadLatestBtn')).toBeVisible()

  currentRevision = 2
  await page.locator('#reloadLatestBtn').click()

  await expect(page.locator('#studioErrorBanner')).toHaveCount(0)
  await expect(page.locator('#view-studio')).toContainText('Phiên bản nháp #2')

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('413 Payload Too Large on Queue PDF upload allows retry to 201 and maps PENDING_INTAKE badge', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [413])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)
  let uploadAttempts = 0
  let capturedCsrf = null

  await page.route('**/api/v1/documents', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ documents: [] }),
      })
      return
    }
    if (route.request().method() === 'POST') {
      uploadAttempts += 1
      capturedCsrf = route.request().headers()['x-csrf-token'] ?? null
      if (uploadAttempts === 1) {
        await route.fulfill({
          status: 413,
          contentType: 'application/json',
          body: JSON.stringify({ message: 'Tệp PDF vượt quá 25 MB.' }),
        })
        return
      }
      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify({
          document_id: 'doc-up-1',
          filename: 'ho-so-lon.pdf',
          status: 'PENDING_INTAKE',
          file_size_bytes: 4096,
          total_pages: 3,
          processed_pages: 0,
          job_id: 'job-up-1',
        }),
      })
      return
    }
    await route.abort()
  })

  await page.goto('/#queue')
  await expect(page.locator('#view-queue')).toContainText('Không có tài liệu phù hợp.')

  await page.locator('#pdfUploadInput').setInputFiles({
    name: 'ho-so-lon.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4\n%%EOF\n'),
  })

  const uploadBanner = page.locator('#queueUploadErrorBanner')
  await expect(uploadBanner).toBeVisible()
  await expect(uploadBanner).toContainText('Tệp PDF vượt quá 25 MB.')
  await expect(page.locator('#retryUploadBtn')).toBeEnabled()
  expect(capturedCsrf).toBe('test-csrf')

  await page.locator('#retryUploadBtn').click()

  await expect(uploadBanner).toHaveCount(0)
  await expect(
    page.locator('#view-queue').getByText('ho-so-lon.pdf').filter({ visible: true }),
  ).toBeVisible()
  await expect(
    page.locator('#view-queue .badge', { hasText: 'Đang chạy OCR' }).filter({ visible: true }),
  ).toBeVisible()

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('422 Unprocessable Entity surfaces validation messages on both Queue upload and Studio save', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [422])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  await page.route('**/api/v1/documents', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ documents: [DOC_ITEM] }),
      })
      return
    }
    if (route.request().method() === 'POST') {
      await route.fulfill({
        status: 422,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'Tệp không đúng cấu trúc PDF.' }),
      })
      return
    }
    await route.abort()
  })

  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(makeReviewPayload(1)),
      })
      return
    }
    if (route.request().method() === 'PATCH') {
      await route.fulfill({
        status: 422,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'Tọa độ vùng vượt kích thước trang.' }),
      })
      return
    }
    await route.abort()
  })

  await page.goto('/#queue')
  await expect(
    page.locator('#view-queue').getByText('ho-so-api-1.pdf').filter({ visible: true }),
  ).toBeVisible()

  await page.locator('#pdfUploadInput').setInputFiles({
    name: 'bad.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4\n%%EOF\n'),
  })

  await expect(page.locator('#queueUploadErrorBanner')).toBeVisible()
  await expect(page.locator('#queueUploadErrorBanner')).toContainText(
    'Tệp không đúng cấu trúc PDF.',
  )
  await expect(page.locator('#retryUploadBtn')).toBeVisible()

  await page.locator('[data-nav="studio"]').click()
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 1 / 1')

  await page.locator('#hideField').click()
  await expect(page.locator('#studioErrorBanner')).toBeVisible()
  await expect(page.locator('#studioErrorBanner')).toContainText(
    'Tọa độ vùng vượt kích thước trang.',
  )
  await expect(page.locator('#studioSvg')).toBeVisible()

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('401 on Queue upload clears state and in-flight upload resolving after 401 does not resurrect state or toast', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [401])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let deferUpload = false
  let markUploadStarted
  const uploadStarted = new Promise((resolve) => {
    markUploadStarted = resolve
  })
  let releaseUpload
  const uploadGate = new Promise((resolve) => {
    releaseUpload = resolve
  })

  await page.route('**/api/v1/documents', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ documents: [DOC_ITEM] }),
      })
      return
    }
    if (route.request().method() === 'POST') {
      if (!deferUpload) {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ message: 'QUEUE_SECRET' }),
        })
        return
      }
      markUploadStarted()
      await uploadGate
      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify({
          document_id: 'doc-late-1',
          filename: 'late-upload.pdf',
          status: 'PENDING_INTAKE',
          file_size_bytes: 2048,
          total_pages: 1,
          processed_pages: 0,
        }),
      })
      return
    }
    await route.abort()
  })

  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(makeReviewPayload(1)),
      })
      return
    }
    if (route.request().method() === 'PATCH') {
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'SESSION_REVOKED' }),
      })
      return
    }
    await route.abort()
  })

  // Case A: Direct 401 from Queue POST /api/v1/documents
  await page.goto('/#queue')
  await expect(page.locator('#navCountQueue')).toHaveText('1')
  await page.locator('#pdfUploadInput').setInputFiles({
    name: 'expired.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4\n%%EOF\n'),
  })

  const banner = page.locator('#authExpiredBanner')
  await expect(banner).toBeVisible()
  await expect(banner).not.toContainText('QUEUE_SECRET')
  await expect(page.locator('#view-queue')).toHaveCount(0)
  await expect(page.locator('#navCountQueue')).toHaveText('0')
  await expect(page.locator('#toastRegion .toast-card')).toHaveCount(0)

  // Case B: In-flight Queue upload resolves 201 after Studio 401 unmounts Queue
  deferUpload = true
  await page.reload()
  await expect(page.locator('#navCountQueue')).toHaveText('1')
  await page.locator('#pdfUploadInput').setInputFiles({
    name: 'late-upload.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4\n%%EOF\n'),
  })
  await uploadStarted

  await page.locator('[data-nav="studio"]').click()
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 1 / 1')
  await page.locator('#hideField').click()
  await expect(banner).toBeVisible()

  releaseUpload()
  await page.waitForTimeout(100)

  await expect(banner).toBeVisible()
  await expect(page.locator('#navCountQueue')).toHaveText('0')
  await expect(page.locator('#toastRegion .toast-card')).toHaveCount(0)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Queue upload 201 syncs docList so clicking Mở Studio loads the uploaded document', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  await page.route('**/api/v1/documents', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ documents: [] }),
      })
      return
    }
    if (route.request().method() === 'POST') {
      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify(DOC_ITEM),
      })
      return
    }
    await route.abort()
  })

  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(makeReviewPayload(1)),
      })
      return
    }
    await route.abort()
  })

  await page.goto('/#queue')
  await expect(page.locator('#view-queue')).toContainText('Không có tài liệu phù hợp.')

  await page.locator('#pdfUploadInput').setInputFiles({
    name: 'ho-so-api-1.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4\n%%EOF\n'),
  })

  await expect(
    page.locator('#view-queue').getByText('ho-so-api-1.pdf').filter({ visible: true }),
  ).toBeVisible()

  await page.locator('#view-queue a[data-open="studio"]').filter({ visible: true }).first().click()
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 1 / 1')
  await expect(page.locator('#studioSvg')).toBeVisible()
  await expect(page.locator('#sampleDocSelect')).toHaveValue('doc-api-1')

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('FE-01 unauthenticated /auth/me 401 blocks workspace mount and skips documents fetch', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [401])
  let docsRequested = 0

  await page.route('**/api/v1/auth/me', async (route) => {
    await route.fulfill({
      status: 401,
      contentType: 'application/json',
      body: JSON.stringify({ error_code: 'AUTHENTICATION_REQUIRED', message: 'RAW_SECRET' }),
    })
  })
  await page.route('**/api/v1/documents**', async (route) => {
    docsRequested += 1
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [DOC_ITEM] }),
    })
  })

  await page.goto('/#studio')
  await expect(page.locator('#authExpiredBanner')).toBeVisible()
  await expect(page.locator('#authExpiredBanner')).not.toContainText('RAW_SECRET')
  await expect(page.locator('#studioSvg')).toHaveCount(0)
  await expect(page.locator('#currentUserBadge')).toHaveCount(0)
  await expect(page.locator('#logoutBtn')).toHaveCount(0)
  expect(docsRequested).toBe(0)
  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('FE-01 /login/ signs in without CSRF cookie, redirects authenticated users, and handles ?logged_out=1', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [401])
  let authenticated = false
  let loginCsrfHeader = 'unset'

  await page.route('**/api/v1/auth/me', async (route) => {
    if (!authenticated) {
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ error_code: 'AUTHENTICATION_REQUIRED' }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ user_id: 'u-1', username: 'reviewer', role: 'reviewer', is_active: true }),
    })
  })
  await page.route('**/api/v1/auth/login', async (route) => {
    loginCsrfHeader = route.request().headers()['x-csrf-token'] ?? null
    authenticated = true
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ user: { user_id: 'u-1', username: 'reviewer', role: 'reviewer' } }),
    })
  })
  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [] }),
    })
  })

  await page.goto('/login/?logged_out=1')
  await expect(page.locator('.login-alert--info')).toContainText('đã đăng xuất')
  await expect.poll(() => new URL(page.url()).search).toBe('')

  await page.locator('#username').fill('reviewer')
  await page.locator('#password').fill('demo-pass')
  await page.locator('button.submit').click()

  await page.waitForURL('**/#queue')
  expect(loginCsrfHeader).toBeNull()
  await expect(page.locator('#currentUserBadge')).toHaveText('reviewer')
  await expect(page.locator('#logoutBtn')).toBeVisible()

  await page.goto('/login/?logged_out=1')
  await page.waitForURL('**/#queue')

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('FE-01 /login/ clears password on 401/429 and stays usable when /auth/me returns 503', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [401, 429, 503])
  let loginAttempt = 0

  await page.route('**/api/v1/auth/me', async (route) => {
    await route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({ message: 'UPSTREAM_DOWN' }),
    })
  })
  await page.route('**/api/v1/auth/login', async (route) => {
    loginAttempt += 1
    if (loginAttempt === 1) {
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ error_code: 'INVALID_CREDENTIALS', message: 'RAW_ENGLISH_ERROR' }),
      })
      return
    }
    await route.fulfill({
      status: 429,
      contentType: 'application/json',
      body: JSON.stringify({ details: { retry_after_seconds: 15 }, message: 'RATE_RAW' }),
    })
  })

  await page.goto('/login/')
  await expect(page.locator('fieldset')).toBeEnabled()
  await expect(page.locator('.login-alert--error')).toBeVisible()
  await expect(page.locator('.login-alert--error')).not.toContainText('UPSTREAM_DOWN')

  await page.locator('#username').fill('reviewer')
  await page.locator('#password').fill('wrong-pw')
  await page.locator('button.submit').click()

  await expect(page.locator('.login-alert--error')).toContainText('Tên đăng nhập hoặc mật khẩu không đúng.')
  await expect(page.locator('.login-alert--error')).not.toContainText('RAW_ENGLISH_ERROR')
  await expect(page.locator('#password')).toHaveValue('')
  await expect(page.locator('#password')).toBeFocused()

  await page.locator('#password').fill('still-wrong')
  await page.locator('button.submit').click()
  await expect(page.locator('.login-alert--error')).toContainText('15 giây')
  await expect(page.locator('#password')).toHaveValue('')

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('FE-01 logout recovers missing CSRF via /auth/me, retries on 403, and blocks redirect on 500 without leaking PII', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [401, 403, 500])
  let meCalls = 0
  let reissuedCount = 0
  let hasCsrfCookie = false
  let logoutAttempts = 0
  const logoutCsrfHeaders = []

  await page.route('**/api/v1/auth/me', async (route) => {
    meCalls += 1
    if (!hasCsrfCookie) {
      reissuedCount += 1
      hasCsrfCookie = true
      await page.context().addCookies([
        { name: 'csrf_token', value: `recovered-csrf-${reissuedCount}`, url: 'http://127.0.0.1:4176' },
      ])
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ user_id: 'u-1', username: 'reviewer', role: 'reviewer', is_active: true }),
    })
  })
  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [DOC_ITEM] }),
    })
  })
  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(makeReviewPayload(1)),
    })
  })
  await page.route('**/api/v1/auth/logout', async (route) => {
    logoutAttempts += 1
    logoutCsrfHeaders.push(route.request().headers()['x-csrf-token'] ?? null)
    if (logoutAttempts === 1) {
      await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({}) })
      return
    }
    if (logoutAttempts === 2) {
      hasCsrfCookie = false
      await page.context().clearCookies()
      await route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({}) })
      return
    }
    hasCsrfCookie = false
    await route.fulfill({ status: 204 })
  })

  await page.goto('/#queue')
  await expect(page.locator('#logoutBtn')).toBeVisible()
  // Initial /auth/me issued recovered-csrf-1; clear it after mount to test logout CSRF recovery
  hasCsrfCookie = false
  await page.context().clearCookies()
  await page.locator('#logoutBtn').click()

  await expect(page.locator('#logoutErrorBanner')).toBeVisible()
  await expect(page.locator('#retryLogoutBtn')).toBeVisible()
  await expect(page.locator('#view-queue')).toHaveCount(0)
  await expect(page.locator('#navCountQueue')).toHaveText('0')
  expect(page.url()).not.toContain('/login/')

  // Retry sends recovered-csrf-2 -> hits 403 & clears cookie -> /auth/me issues recovered-csrf-3 -> retries logout 204
  await page.locator('#retryLogoutBtn').click()
  await page.waitForURL('**/login/**')
  expect(meCalls).toBeGreaterThanOrEqual(3)
  expect(reissuedCount).toBeGreaterThanOrEqual(3)
  expect(logoutAttempts).toBe(3)
  expect(logoutCsrfHeaders).toEqual(['recovered-csrf-2', 'recovered-csrf-2', 'recovered-csrf-3'])

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('UUID rotation keeps queued mutations alive, preserves manual selection across Undo, and guards 0-page lock', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let releaseViewedPatch
  const viewedPatchStarted = new Promise((resolve) => {
    releaseViewedPatch = resolve
  })
  let resolveViewedGate
  const viewedGate = new Promise((resolve) => {
    resolveViewedGate = resolve
  })

  let patchCount = 0
  const sentRegionIds = []

  const doc1 = { ...DOC_ITEM, document_id: 'doc-api-1', title: 'Hồ sơ #1' }
  const docEmpty = { ...DOC_ITEM, document_id: 'doc-empty', title: 'Hồ sơ 0 trang', total_pages: 0, processed_pages: 0 }

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [doc1, docEmpty] }),
    })
  })

  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      const initial = makeReviewPayload(1)
      initial.reviewed_pages = { '1': false }
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(initial) })
      return
    }
    if (route.request().method() === 'PATCH') {
      patchCount += 1
      const body = route.request().postDataJSON()
      sentRegionIds.push(body.regions.map((r) => r.region_id))

      if (patchCount === 1) {
        releaseViewedPatch()
        await viewedGate
        const rev2 = makeReviewPayload(2)
        rev2.regions[0].region_id = 'reg-rotated-2'
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(rev2) })
        return
      }
      const nextRev = patchCount + 1
      const revPayload = makeReviewPayload(nextRev)
      revPayload.regions = body.regions.map((r, idx) => ({
        region_id: r.status === 'MANUAL' ? `srv-manual-${nextRev}-${idx}` : `reg-rotated-${nextRev}-${idx}`,
        page_number: r.page_number,
        label: r.status === 'MANUAL' ? 'Vùng thủ công' : 'Họ tên 01',
        canonical_group: r.canonical_group,
        status: r.status,
        provenance: r.status === 'MANUAL' ? 'manual' : 'auto',
        source: r.status === 'MANUAL' ? 'manual' : 'model',
        score: r.status === 'MANUAL' ? 1 : 0.91,
        visual_rects: r.visual_rects,
      }))
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(revPayload) })
      return
    }
    await route.abort()
  })

  await page.route('**/api/v1/documents/doc-empty/review', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        document_id: 'doc-empty',
        title: 'Hồ sơ 0 trang',
        filename: 'empty.pdf',
        revision_no: 1,
        revision_status: 'DRAFT',
        reviewed_pages: {},
        locked_revision: null,
        pages: [],
        regions: [],
      }),
    })
  })

  await page.goto('/#studio')
  await viewedPatchStarted
  await page.locator('#hideField').click()
  resolveViewedGate()

  await expect.poll(() => patchCount).toBe(2)
  expect(sentRegionIds[1]).toEqual(['reg-rotated-2'])
  await expect(page.locator('#keepField')).toBeVisible()

  await page.locator('#drawModeBtn').click()
  const svgBox = await page.locator('#studioSvg').boundingBox()
  await page.mouse.move(svgBox.x + 80, svgBox.y + 120)
  await page.mouse.down()
  await page.mouse.move(svgBox.x + 180, svgBox.y + 170)
  await page.mouse.up()

  await expect.poll(() => patchCount).toBe(3)
  await expect(page.locator('#keepField')).toContainText('Xóa')
  await expect(page.locator('#undoBtn')).toBeEnabled()
  await page.locator('#undoBtn').click()
  await expect.poll(() => patchCount).toBe(4)
  expect(sentRegionIds[3]).toEqual(['reg-rotated-4-0'])
  await expect(page.locator('#keepField')).toBeVisible()
  await expect(page.locator('#keepField')).not.toContainText('Xóa')

  await expect(page.locator('#redoBtn')).toBeEnabled()
  await page.locator('#redoBtn').click()
  await expect.poll(() => patchCount).toBe(5)
  await expect(page.locator('#keepField')).toContainText('Xóa')

  await page.locator('#sampleDocSelect').selectOption('doc-empty')
  await expect(page.locator('#sampleDocSelect')).toBeVisible()
  await expect(page.locator('#lockRevisionBtn')).toBeDisabled()
  await expect(page.locator('#lockGateReason')).toContainText('chưa có trang')

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('409 Conflict reload clears Undo history so old manual edits are not replayed', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [409])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let patchCount = 0
  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [DOC_ITEM] }),
    })
  })
  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      const payload = makeReviewPayload(patchCount > 0 ? 2 : 1)
      if (patchCount > 0) {
        payload.regions.push({
          region_id: 'other-tab-manual',
          page_number: 1,
          label: 'Vùng từ tab khác',
          canonical_group: 'MANUAL',
          status: 'MANUAL',
          provenance: 'manual',
          source: 'manual',
          score: 1,
          visual_rects: [[220, 220, 300, 260]],
        })
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(payload),
      })
      return
    }
    if (route.request().method() === 'PATCH') {
      patchCount += 1
      if (patchCount === 1) {
        const rev2 = makeReviewPayload(2)
        rev2.regions[0].status = 'ACCEPTED'
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(rev2) })
        return
      }
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'Revision conflict' }),
      })
      return
    }
    await route.abort()
  })

  await page.goto('/#studio')
  await page.locator('#hideField').click()
  await expect(page.locator('#undoBtn')).toBeEnabled()

  await page.locator('#keepField').click()
  await expect(page.locator('#reloadLatestBtn')).toBeVisible()
  await page.locator('#reloadLatestBtn').click()
  await expect(page.locator('#reloadLatestBtn')).toHaveCount(0)
  await expect(page.locator('#undoBtn')).toBeDisabled()

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Switching documents discards queued PATCH for the previous document instead of applying it to the new document', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let releaseDoc1Patch
  const doc1PatchStarted = new Promise((resolve) => {
    releaseDoc1Patch = resolve
  })
  let resolveDoc1Gate
  const doc1Gate = new Promise((resolve) => {
    resolveDoc1Gate = resolve
  })

  let doc1PatchCount = 0
  let doc2PatchCount = 0

  const doc1 = { ...DOC_ITEM, document_id: 'doc-api-1', title: 'Hồ sơ #1' }
  const doc2 = { ...DOC_ITEM, document_id: 'doc-api-2', title: 'Hồ sơ #2' }

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [doc1, doc2] }),
    })
  })
  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(makeReviewPayload(1)),
      })
      return
    }
    if (route.request().method() === 'PATCH') {
      doc1PatchCount += 1
      releaseDoc1Patch()
      await doc1Gate
      const rev2 = makeReviewPayload(2)
      rev2.regions[0].status = 'ACCEPTED'
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(rev2) })
      return
    }
    await route.abort()
  })
  await page.route('**/api/v1/documents/doc-api-2/review', async (route) => {
    if (route.request().method() === 'GET') {
      const p2 = makeReviewPayload(1)
      p2.document_id = 'doc-api-2'
      p2.title = 'Hồ sơ #2'
      p2.regions[0].region_id = 'reg-doc2-1'
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(p2) })
      return
    }
    if (route.request().method() === 'PATCH') {
      doc2PatchCount += 1
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(makeReviewPayload(2)) })
      return
    }
    await route.abort()
  })

  await page.goto('/#studio')
  await page.locator('#hideField').click()
  await doc1PatchStarted
  // Queue a second mutation while doc1 PATCH #1 is in flight, then switch to doc2
  await page.locator('#keepField').click()
  await page.locator('#sampleDocSelect').selectOption('doc-api-2')
  await expect(page.locator('#sampleDocSelect')).toHaveValue('doc-api-2')
  resolveDoc1Gate()
  await page.waitForTimeout(150)

  expect(doc1PatchCount).toBe(1)
  expect(doc2PatchCount).toBe(0)
  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Leaving workspace to #lp clears previous user session data before returning to #queue', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [])
  await setCsrfCookie(page, 'test-csrf')
  let activeUsername = 'reviewer_one'

  await page.route('**/api/v1/auth/me', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        user_id: activeUsername,
        username: activeUsername,
        role: 'reviewer',
        is_active: true,
      }),
    })
  })
  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents:
          activeUsername === 'reviewer_one'
            ? [{ ...DOC_ITEM, filename: 'user1-secret.pdf' }]
            : [{ ...DOC_ITEM, document_id: 'doc-2', filename: 'user2-clean.pdf' }],
      }),
    })
  })
  await page.route('**/api/v1/documents/*/review', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(makeReviewPayload(1)),
    })
  })

  await page.goto('/#queue')
  await expect(page.locator('#currentUserBadge')).toHaveText('reviewer_one')
  await expect(page.locator('#view-queue')).toContainText('user1-secret.pdf')

  await page.evaluate(() => {
    location.hash = 'lp'
  })
  activeUsername = 'reviewer_two'
  await page.evaluate(() => {
    location.hash = 'queue'
  })

  await expect(page.locator('#currentUserBadge')).toHaveText('reviewer_two')
  await expect(page.locator('#view-queue')).toContainText('user2-clean.pdf')
  await expect(page.locator('#view-queue')).not.toContainText('user1-secret.pdf')
  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Switching to loading Doc B disables Studio edits and discards any late Doc A 409 error', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [409])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let releaseDoc1Patch
  const doc1PatchStarted = new Promise((resolve) => {
    releaseDoc1Patch = resolve
  })
  let resolveDoc1Patch
  const doc1PatchGate = new Promise((resolve) => {
    resolveDoc1Patch = resolve
  })
  let resolveDoc2Get
  const doc2GetGate = new Promise((resolve) => {
    resolveDoc2Get = resolve
  })

  let doc2PatchCalls = 0
  let doc2LockCalls = 0

  const doc1 = { ...DOC_ITEM, document_id: 'doc-api-1', title: 'Hồ sơ #1' }
  const doc2 = { ...DOC_ITEM, document_id: 'doc-api-2', title: 'Hồ sơ #2' }

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [doc1, doc2] }),
    })
  })
  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(makeReviewPayload(1)),
      })
      return
    }
    if (route.request().method() === 'PATCH') {
      releaseDoc1Patch()
      await doc1PatchGate
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({ message: 'Stale conflict on Doc 1' }),
      })
      return
    }
    await route.abort()
  })
  await page.route('**/api/v1/documents/doc-api-2/review**', async (route) => {
    if (route.request().method() === 'GET') {
      await doc2GetGate
      const p2 = makeReviewPayload(1)
      p2.document_id = 'doc-api-2'
      p2.title = 'Hồ sơ #2'
      p2.regions[0].region_id = 'reg-doc2-1'
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(p2) })
      return
    }
    if (route.request().method() === 'PATCH') doc2PatchCalls += 1
    if (route.request().url().endsWith('/lock')) doc2LockCalls += 1
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(makeReviewPayload(2)) })
  })

  await page.goto('/#studio')
  await page.locator('#hideField').click()
  await doc1PatchStarted

  await page.locator('#sampleDocSelect').selectOption('doc-api-2')
  // While GET Doc 2 is still in flight, Studio actions on stale Doc 1 are disabled
  await expect(page.locator('#acceptAllBtn')).toBeDisabled()
  await expect(page.locator('#lockRevisionBtn')).toBeDisabled()

  resolveDoc2Get()
  await expect(page.locator('#acceptAllBtn')).toBeEnabled()
  resolveDoc1Patch()
  await page.waitForTimeout(150)

  await expect(page.locator('#studioErrorBanner')).toHaveCount(0)
  await expect(page.locator('#reloadLatestBtn')).toHaveCount(0)
  expect(doc2PatchCalls).toBe(0)
  expect(doc2LockCalls).toBe(0)
  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('PATCH returning jumped revision (N+2) clears Undo history to protect concurrent manual edits', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: [DOC_ITEM] }),
    })
  })
  await page.route('**/api/v1/documents/doc-api-1/review', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(makeReviewPayload(1)),
      })
      return
    }
    if (route.request().method() === 'PATCH') {
      const rev3 = makeReviewPayload(3)
      rev3.regions[0].status = 'ACCEPTED'
      rev3.regions.push({
        region_id: 'manual-from-tab-2',
        page_number: 1,
        label: 'Vùng thủ công tab 2',
        canonical_group: 'MANUAL',
        status: 'MANUAL',
        provenance: 'manual',
        source: 'manual',
        score: 1,
        visual_rects: [[220, 220, 310, 260]],
      })
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(rev3),
      })
      return
    }
    await route.abort()
  })

  await page.goto('/#studio')
  await page.locator('#hideField').click()
  await expect(page.locator('#cntAccepted')).toHaveText('2')
  await expect(page.locator('#undoBtn')).toBeDisabled()
  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('FE-04, FE-11 & FE-12: jobs polling, export/verification + fail-closed 409 download, and inline delete revocation', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [404, 409])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let deleted = false
  let exportTriggered = false
  let downloadAttempts = 0

  const DOC_LOCKED = {
    document_id: 'doc-pr38-1',
    filename: 'hop-dong-pr38.pdf',
    status: 'ANALYZED',
    page_count: 1,
    processed_pages: 1,
    total_pages: 1,
    file_size_bytes: 2048,
    page_type: 'NATIVE',
  }

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: deleted ? [] : [DOC_LOCKED] }),
    })
  })

  await page.route('**/api/v1/documents/doc-pr38-1/review', async (route) => {
    if (deleted) {
      await route.fulfill({
        status: 404,
        contentType: 'application/json',
        body: JSON.stringify({ error_code: 'DOCUMENT_NOT_FOUND', message: 'Not found' }),
      })
      return
    }
    const payload = makeReviewPayload(2)
    payload.document_id = 'doc-pr38-1'
    payload.filename = 'hop-dong-pr38.pdf'
    payload.revision_status = 'LOCKED'
    payload.locked_revision = {
      revision_id: 'rev-locked-2',
      revision_no: 2,
      document_id: 'doc-pr38-1',
      filename: 'hop-dong-pr38.pdf',
      status: 'LOCKED',
      verification_status: 'INCONCLUSIVE',
      locked_at: '2026-12-10T00:00:00Z',
      regions: payload.regions.map((r) => ({ ...r, status: 'ACCEPTED' })),
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(payload),
    })
  })

  await page.route('**/api/v1/documents/doc-pr38-1/jobs', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        jobs: [
          {
            job_id: exportTriggered ? 'job-exp-1' : 'job-ana-1',
            document_id: 'doc-pr38-1',
            job_type: exportTriggered ? 'EXPORT' : 'ANALYZE',
            status: 'SUCCEEDED',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-pr38-1/exports', async (route) => {
    if (route.request().method() === 'POST') {
      exportTriggered = true
      await route.fulfill({
        status: 202,
        contentType: 'application/json',
        body: JSON.stringify({
          job_id: 'job-exp-1',
          document_id: 'doc-pr38-1',
          revision_no: 2,
          status: 'QUEUED',
          idempotency_key: 'export:doc-pr38-1:r2',
          reused: false,
        }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        exports: exportTriggered
          ? [
              {
                export_id: 'exp-pr38-1',
                document_id: 'doc-pr38-1',
                revision_no: 2,
                download_url: '/api/v1/documents/doc-pr38-1/exports/exp-pr38-1/download',
                sha256_checksum: 'deadbeef1234567890',
                verification_status: 'PASS',
                created_at: '2026-12-10T00:01:00Z',
              },
            ]
          : [],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-pr38-1/verification', async (route) => {
    if (!exportTriggered) {
      await route.fulfill({
        status: 404,
        contentType: 'application/json',
        body: JSON.stringify({
          error_code: 'VERIFICATION_REPORT_NOT_FOUND',
          message: 'Verification report not found.',
        }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        report_id: 'rep-pr38-1',
        export_id: 'exp-pr38-1',
        document_id: 'doc-pr38-1',
        revision_no: 2,
        overall_status: 'PASS',
        details: { text_leaks: 0, metadata_purged: true },
        created_at: '2026-12-10T00:01:00Z',
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-pr38-1/exports/exp-pr38-1/download', async (route) => {
    downloadAttempts += 1
    if (downloadAttempts === 1) {
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({
          error_code: 'VERIFICATION_NOT_PASSED',
          message: 'Kiểm định DLP chưa đạt chuẩn PASS (fail-closed).',
        }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      headers: {
        'content-type': 'application/pdf',
        'content-disposition': 'attachment; filename="hop-dong-pr38_redacted.pdf"',
      },
      body: '%PDF-1.4\n%%EOF\n',
    })
  })

  await page.route('**/api/v1/documents/doc-pr38-1', async (route) => {
    if (route.request().method() === 'DELETE') {
      deleted = true
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          document_id: 'doc-pr38-1',
          status: 'DELETED',
          deleted_at: '2026-12-10T00:05:00Z',
          cancelled_jobs: 0,
          purged_files: 3,
        }),
      })
      return
    }
    await route.abort()
  })

  // Navigate to DLP and trigger export -> PASS -> 409 fail-closed -> 200 PDF download
  await page.goto('/#dlp')
  await expect(page.locator('#triggerExportBtn')).toBeEnabled()
  await expect(page.locator('#downloadExportBtn')).toBeDisabled()

  await page.locator('#triggerExportBtn').click()
  await expect(page.locator('#dlpExportMeta')).toContainText('exp-pr38-1')
  await expect(page.locator('#dlpVerificationDetails')).toContainText('metadata_purged')
  await expect(page.locator('#downloadExportBtn')).toBeEnabled()

  // First click simulates 409 fail-closed from /download
  await page.locator('#downloadExportBtn').click()
  await expect(page.locator('#dlpErrorBanner')).toContainText('fail-closed')

  // Second click downloads PDF blob
  const downloadPromise = page.waitForEvent('download')
  await page.locator('#downloadExportBtn').click()
  const download = await downloadPromise
  expect(download.suggestedFilename()).toBe('hop-dong-pr38_redacted.pdf')

  // Navigate to Queue and delete document with inline confirmation -> revokes active DLP state
  await page.locator('[data-nav="queue"]').click()
  await expect(page.locator('#queueTableBody')).toContainText('hop-dong-pr38.pdf')
  await page.locator('[data-delete="doc-pr38-1"]').filter({ visible: true }).click()
  await page.locator('[data-confirm-delete="doc-pr38-1"]').filter({ visible: true }).click()

  await expect(page.locator('#queueTableBody')).not.toContainText('hop-dong-pr38.pdf')
  await expect(page.locator('#toastRegion')).toContainText('dọn 3 tệp')

  // Active state was revoked on DLP as well
  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#dlpNoRevisionBanner')).toBeVisible()

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('FE-04 polling transitions processing doc to review_ready, stops polling, and revokes DOCUMENT_NOT_FOUND', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [404])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let doc1JobsPollCount = 0
  let doc2JobsPollCount = 0
  let doc1Finished = false
  let doc2Revoked = false

  await page.route('**/api/v1/documents', async (route) => {
    const docs = [
      {
        document_id: 'doc-poll-1',
        filename: 'poll-ready.pdf',
        status: doc1Finished ? 'ANALYZED' : 'PENDING_INTAKE',
        page_count: 1,
        processed_pages: doc1Finished ? 1 : 0,
        total_pages: 1,
        file_size_bytes: 1024,
        page_type: 'NATIVE',
      },
    ]
    if (!doc2Revoked) {
      docs.push({
        document_id: 'doc-poll-2',
        filename: 'poll-deleted.pdf',
        status: 'PENDING_INTAKE',
        page_count: 1,
        processed_pages: 0,
        total_pages: 1,
        file_size_bytes: 1024,
        page_type: 'NATIVE',
      })
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ documents: docs }),
    })
  })

  await page.route('**/api/v1/documents/doc-poll-1/review', async (route) => {
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-poll-1'
    payload.filename = 'poll-ready.pdf'
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(payload),
    })
  })

  await page.route('**/api/v1/documents/doc-poll-2/review', async (route) => {
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({ error_code: 'DOCUMENT_NOT_FOUND', message: 'Document deleted' }),
    })
  })

  await page.route('**/api/v1/documents/doc-poll-1/jobs', async (route) => {
    doc1JobsPollCount += 1
    if (doc1JobsPollCount === 1) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          jobs: [
            {
              job_id: 'job-poll-1',
              document_id: 'doc-poll-1',
              job_type: 'ANALYZE',
              status: 'RUNNING',
              attempt: 1,
              max_attempts: 3,
              error_message: null,
            },
          ],
        }),
      })
      return
    }
    doc1Finished = true
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        jobs: [
          {
            job_id: 'job-poll-1',
            document_id: 'doc-poll-1',
            job_type: 'ANALYZE',
            status: 'SUCCEEDED',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-poll-2/jobs', async (route) => {
    doc2JobsPollCount += 1
    doc2Revoked = true
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({ error_code: 'DOCUMENT_NOT_FOUND', message: 'Document not found' }),
    })
  })

  await page.goto('/#queue')
  await expect(page.locator('#queueTableBody')).toContainText('poll-ready.pdf')
  await expect(page.locator('#queueTableBody')).toContainText('poll-deleted.pdf')

  // Wait for two 3.5s poll cycles: poll #1 (RUNNING + 404), poll #2 (SUCCEEDED)
  await expect(page.locator('#queueTableBody')).toContainText('Chờ duyệt', { timeout: 12000 })
  await expect(page.locator('#queueTableBody')).not.toContainText('poll-deleted.pdf', { timeout: 8000 })

  const pollsAfterTerminal1 = doc1JobsPollCount
  const pollsAfterTerminal2 = doc2JobsPollCount
  expect(pollsAfterTerminal1).toBeGreaterThanOrEqual(2)
  expect(pollsAfterTerminal2).toBe(1)

  // Confirm polling actually stopped after reaching terminal state / 404 revocation
  await page.waitForTimeout(4200)
  expect(doc1JobsPollCount).toBe(pollsAfterTerminal1)
  expect(doc2JobsPollCount).toBe(pollsAfterTerminal2)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Cross-document DLP isolation and export-level 404 non-eviction', async ({ page }) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [404, 500])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-iso-a',
            filename: 'doc-a-pass.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 2048,
            page_type: 'NATIVE',
          },
          {
            document_id: 'doc-iso-b',
            filename: 'doc-b-locked.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 2048,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-iso-a/review', async (route) => {
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-iso-a'
    payload.filename = 'doc-a-pass.pdf'
    payload.revision_status = 'LOCKED'
    payload.locked_revision = {
      revision_id: 'rev-a-1',
      revision_no: 1,
      document_id: 'doc-iso-a',
      filename: 'doc-a-pass.pdf',
      status: 'LOCKED',
      verification_status: 'PASS',
      locked_at: '2026-12-10T00:00:00Z',
      regions: payload.regions.map((r) => ({ ...r, status: 'ACCEPTED' })),
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-iso-b/review', async (route) => {
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-iso-b'
    payload.filename = 'doc-b-locked.pdf'
    payload.revision_status = 'LOCKED'
    payload.locked_revision = {
      revision_id: 'rev-b-1',
      revision_no: 1,
      document_id: 'doc-iso-b',
      filename: 'doc-b-locked.pdf',
      status: 'LOCKED',
      verification_status: 'INCONCLUSIVE',
      locked_at: '2026-12-10T00:00:00Z',
      regions: payload.regions.map((r) => ({ ...r, status: 'ACCEPTED' })),
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-iso-a/exports', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        exports: [
          {
            export_id: 'exp-a-1',
            document_id: 'doc-iso-a',
            revision_no: 1,
            download_url: '/api/v1/documents/doc-iso-a/exports/exp-a-1/download',
            sha256_checksum: 'aaaa1111bbbb2222',
            verification_status: 'PASS',
            created_at: '2026-12-10T00:01:00Z',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-iso-a/verification', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        report_id: 'rep-a-1',
        export_id: 'exp-a-1',
        document_id: 'doc-iso-a',
        revision_no: 1,
        overall_status: 'PASS',
        details: { text_leaks: 0 },
        created_at: '2026-12-10T00:01:00Z',
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-iso-a/jobs', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ jobs: [] }) })
  })

  await page.route('**/api/v1/documents/doc-iso-a/exports/exp-a-1/download', async (route) => {
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({ error_code: 'EXPORT_NOT_FOUND', message: 'Export artifact missing.' }),
    })
  })

  // Doc B has a transient 500 on /exports so if state wasn't cleared on selectDoc, Doc A's PASS would leak!
  await page.route('**/api/v1/documents/doc-iso-b/exports', async (route) => {
    await route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ error_code: 'INTERNAL_ERROR', message: 'Transient error' }),
    })
  })
  await page.route('**/api/v1/documents/doc-iso-b/verification', async (route) => {
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({ error_code: 'VERIFICATION_REPORT_NOT_FOUND', message: 'Not found' }),
    })
  })
  await page.route('**/api/v1/documents/doc-iso-b/jobs', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ jobs: [] }) })
  })

  // 1. Open Doc A on DLP -> sees PASS, SHA-256, enabled download
  await page.goto('/#dlp')
  await expect(page.locator('#dlpExportMeta')).toContainText('aaaa1111bbbb2222')
  await expect(page.locator('#downloadExportBtn')).toBeEnabled()

  // 2. Trigger export-level 404 (EXPORT_NOT_FOUND) -> shows dlpError, does NOT evict doc-iso-a
  await page.locator('#downloadExportBtn').click()
  await expect(page.locator('#dlpErrorBanner')).toContainText('Export artifact missing.')
  await page.locator('[data-nav="queue"]').click()
  await expect(page.locator('#queueTableBody')).toContainText('doc-a-pass.pdf')

  // 3. Switch to Doc B via Studio selector -> DLP must NOT leak Doc A's SHA-256, exp-a-1, or enabled download
  await page.locator('[data-nav="studio"]').click()
  await page.locator('#sampleDocSelect').selectOption('doc-iso-b')
  await expect(page.locator('#sampleDocSelect')).toHaveValue('doc-iso-b')
  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#dlpErrorBanner')).toContainText('Yêu cầu API thất bại (500).')
  await expect(page.locator('#dlpErrorBanner')).not.toContainText('Transient error')
  await expect(page.locator('#dlpExportMeta')).toHaveCount(0)
  await expect(page.locator('#downloadExportBtn')).toBeDisabled()

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

function makeDeferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

test('Test A: FE-04 polling converges CANCELLED terminal job and stops polling', async ({ page }) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page)
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let jobsCalls = 0
  let docsCalls = 0
  let jobCancelled = false

  await page.route('**/api/v1/documents', async (route) => {
    docsCalls += 1
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-cancel-1',
            filename: 'cancel-job.pdf',
            status: jobCancelled ? 'REJECTED' : 'PENDING_INTAKE',
            page_count: 1,
            processed_pages: 0,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-cancel-1/review', async (route) => {
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-cancel-1'
    payload.filename = 'cancel-job.pdf'
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-cancel-1/jobs', async (route) => {
    jobsCalls += 1
    if (jobsCalls === 1) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          jobs: [
            {
              job_id: 'job-cancel-1',
              document_id: 'doc-cancel-1',
              job_type: 'ANALYZE',
              status: 'RUNNING',
              attempt: 1,
              max_attempts: 3,
              error_message: null,
            },
          ],
        }),
      })
      return
    }
    jobCancelled = true
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        jobs: [
          {
            job_id: 'job-cancel-1',
            document_id: 'doc-cancel-1',
            job_type: 'ANALYZE',
            status: 'CANCELLED',
            attempt: 1,
            max_attempts: 3,
            error_message: 'Job cancelled by operator',
          },
        ],
      }),
    })
  })

  await page.goto('/#queue')
  await expect(page.locator('#queueTableBody')).toContainText('cancel-job.pdf')
  await expect(page.locator('#queueTableBody')).toContainText('Lỗi trang OCR', { timeout: 12000 })
  expect(docsCalls).toBeGreaterThanOrEqual(2)

  const settledJobsCalls = jobsCalls
  expect(settledJobsCalls).toBeGreaterThanOrEqual(2)
  await page.waitForTimeout(4200)
  expect(jobsCalls).toBe(settledJobsCalls)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Test B1: /documents 503 recovery retries list sync and flushes deferred Studio refresh', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [503])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let jobsCalls = 0
  let docsCalls = 0
  let reviewCalls = 0
  let jobFinished = false

  await page.route('**/api/v1/documents', async (route) => {
    docsCalls += 1
    if (docsCalls === 2) {
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ error_code: 'SERVICE_UNAVAILABLE', message: 'Temporary 503' }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-b1',
            filename: 'recover-503.pdf',
            status: jobFinished ? 'ANALYZED' : 'PENDING_INTAKE',
            page_count: 1,
            processed_pages: jobFinished ? 1 : 0,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-b1/review', async (route) => {
    reviewCalls += 1
    const payload = makeReviewPayload(reviewCalls)
    payload.document_id = 'doc-b1'
    payload.filename = 'recover-503.pdf'
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-b1/jobs', async (route) => {
    jobsCalls += 1
    if (jobsCalls === 1) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          jobs: [
            {
              job_id: 'job-b1',
              document_id: 'doc-b1',
              job_type: 'ANALYZE',
              status: 'RUNNING',
              attempt: 1,
              max_attempts: 3,
              error_message: null,
            },
          ],
        }),
      })
      return
    }
    jobFinished = true
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        jobs: [
          {
            job_id: 'job-b1',
            document_id: 'doc-b1',
            job_type: 'ANALYZE',
            status: 'SUCCEEDED',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
        ],
      }),
    })
  })

  await page.goto('/#queue')
  await expect(page.locator('#queueTableBody')).toContainText('recover-503.pdf')
  await expect.poll(() => docsCalls, { timeout: 12000 }).toBe(2)
  expect(reviewCalls).toBe(1)

  // Poll #3 recovers /documents without re-calling /jobs, updates Queue, and flushes Studio refresh
  await expect(page.locator('#queueTableBody')).toContainText('Chờ duyệt PII', { timeout: 10000 })
  await expect.poll(() => reviewCalls, { timeout: 5000 }).toBe(2)
  expect(jobsCalls).toBe(2)
  expect(docsCalls).toBe(3)

  await page.waitForTimeout(4200)
  expect(jobsCalls).toBe(2)
  expect(docsCalls).toBe(3)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Test B2: Mid-poll doc switch guard and concurrent delete non-resurrection', async ({ page }) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page)
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let docsCalls = 0
  let reviewACalls = 0
  let reviewBCalls = 0
  let delCJobPolls = 0
  let docAFinished = false

  const delCJobsStarted = makeDeferred()
  const delCJobsRelease = makeDeferred()
  const docsCall2Started = makeDeferred()
  const docsCall2Release = makeDeferred()

  await page.route('**/api/v1/documents', async (route) => {
    docsCalls += 1
    if (docsCalls === 1) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          documents: [
            {
              document_id: 'doc-sw-a',
              filename: 'switch-a.pdf',
              status: 'PENDING_INTAKE',
              page_count: 1,
              processed_pages: 0,
              total_pages: 1,
              file_size_bytes: 1024,
              page_type: 'NATIVE',
            },
            {
              document_id: 'doc-sw-b',
              filename: 'switch-b.pdf',
              status: 'ANALYZED',
              page_count: 1,
              processed_pages: 1,
              total_pages: 1,
              file_size_bytes: 1024,
              page_type: 'NATIVE',
            },
            {
              document_id: 'doc-del-c',
              filename: 'delete-c.pdf',
              status: 'PENDING_INTAKE',
              page_count: 1,
              processed_pages: 0,
              total_pages: 1,
              file_size_bytes: 1024,
              page_type: 'NATIVE',
            },
          ],
        }),
      })
      return
    }
    if (docsCalls === 2) {
      docsCall2Started.resolve()
      await docsCall2Release.promise
      // Stale snapshot still containing doc-del-c
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          documents: [
            {
              document_id: 'doc-sw-a',
              filename: 'switch-a.pdf',
              status: 'ANALYZED',
              page_count: 1,
              processed_pages: 1,
              total_pages: 1,
              file_size_bytes: 1024,
              page_type: 'NATIVE',
            },
            {
              document_id: 'doc-sw-b',
              filename: 'switch-b.pdf',
              status: 'ANALYZED',
              page_count: 1,
              processed_pages: 1,
              total_pages: 1,
              file_size_bytes: 1024,
              page_type: 'NATIVE',
            },
            {
              document_id: 'doc-del-c',
              filename: 'delete-c.pdf',
              status: 'PENDING_INTAKE',
              page_count: 1,
              processed_pages: 0,
              total_pages: 1,
              file_size_bytes: 1024,
              page_type: 'NATIVE',
            },
          ],
        }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-sw-a',
            filename: 'switch-a.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
          {
            document_id: 'doc-sw-b',
            filename: 'switch-b.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-sw-a/review', async (route) => {
    reviewACalls += 1
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-sw-a'
    payload.filename = 'switch-a.pdf'
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-sw-b/review', async (route) => {
    reviewBCalls += 1
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-sw-b'
    payload.filename = 'switch-b.pdf'
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-sw-a/jobs', async (route) => {
    docAFinished = true
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        jobs: [
          {
            job_id: 'job-sw-a',
            document_id: 'doc-sw-a',
            job_type: 'ANALYZE',
            status: 'SUCCEEDED',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-del-c/jobs', async (route) => {
    delCJobPolls += 1
    if (delCJobPolls === 1) {
      delCJobsStarted.resolve()
      await delCJobsRelease.promise
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        jobs: [
          {
            job_id: 'job-del-c',
            document_id: 'doc-del-c',
            job_type: 'ANALYZE',
            status: 'RUNNING',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-del-c', async (route) => {
    if (route.request().method() === 'DELETE') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          document_id: 'doc-del-c',
          status: 'DELETED',
          deleted_at: '2026-12-21T10:00:00Z',
          cancelled_jobs: 1,
          purged_files: 1,
        }),
      })
      return
    }
    await route.abort()
  })

  await page.goto('/#queue')
  await expect(page.locator('#queueTableBody')).toContainText('delete-c.pdf')

  // Wait for Poll #1 to hold doc-del-c/jobs, delete doc-del-c, then release late RUNNING /jobs
  await delCJobsStarted.promise
  await page.locator('[data-delete="doc-del-c"]').filter({ visible: true }).click()
  await page.locator('[data-confirm-delete="doc-del-c"]').filter({ visible: true }).click()
  await expect(page.locator('#queueTableBody')).not.toContainText('delete-c.pdf')
  delCJobsRelease.resolve()

  // Hold GET /documents (call #2) in-flight while user switches to doc-sw-b
  await docsCall2Started.promise
  expect(docAFinished).toBe(true)
  await page
    .locator('#view-queue tr, #view-queue article.mobile-file')
    .filter({ hasText: 'switch-b.pdf', visible: true })
    .locator('a[data-open="studio"]')
    .click()
  await expect(page.locator('#sampleDocSelect')).toHaveValue('doc-sw-b')
  expect(reviewBCalls).toBe(1)

  docsCall2Release.resolve()
  await page.locator('[data-nav="queue"]').click()
  await expect(
    page.locator('#queueTableBody tr').filter({ hasText: 'switch-a.pdf' }),
  ).toContainText('Chờ duyệt PII', { timeout: 6000 })
  await expect(page.locator('#queueTableBody')).not.toContainText('delete-c.pdf')
  expect(reviewBCalls).toBe(1)
  expect(reviewACalls).toBe(1)

  await page.waitForTimeout(4200)
  await expect(page.locator('#queueTableBody')).not.toContainText('delete-c.pdf')
  expect(reviewBCalls).toBe(1)
  expect(reviewACalls).toBe(1)
  expect(delCJobPolls).toBe(1)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Test B3: Overlapping poll protection via pollInFlightRef prevents concurrent polls and avoids deadlock across trackedPollKey re-run', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page)
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let inFlightPolls = 0
  let maxConcurrentPolls = 0
  let inFlightDocA = 0
  let maxConcurrentDocA = 0
  let inFlightDocB = 0
  let maxConcurrentDocB = 0
  let docAJobPolls = 0
  let docBJobPolls = 0
  let docAFinished = false

  const poll1Started = makeDeferred()
  const poll1Release = makeDeferred()

  await page.route('**/api/v1/documents', async (route) => {
    if (route.request().method() === 'POST') {
      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify({
          document_id: 'doc-ov-b',
          filename: 'overlap-b.pdf',
          status: 'PENDING_INTAKE',
          page_count: 1,
          processed_pages: 0,
          total_pages: 1,
          file_size_bytes: 1024,
          page_type: 'NATIVE',
        }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-ov-a',
            filename: 'overlap-a.pdf',
            status: docAFinished ? 'ANALYZED' : 'PENDING_INTAKE',
            page_count: 1,
            processed_pages: docAFinished ? 1 : 0,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-ov-a/review', async (route) => {
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-ov-a'
    payload.filename = 'overlap-a.pdf'
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-ov-a/jobs', async (route) => {
    inFlightPolls += 1
    inFlightDocA += 1
    maxConcurrentPolls = Math.max(maxConcurrentPolls, inFlightPolls)
    maxConcurrentDocA = Math.max(maxConcurrentDocA, inFlightDocA)
    docAJobPolls += 1
    try {
      if (docAJobPolls === 1) {
        poll1Started.resolve()
        await poll1Release.promise
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            jobs: [
              {
                job_id: 'job-ov-a',
                document_id: 'doc-ov-a',
                job_type: 'ANALYZE',
                status: 'RUNNING',
                attempt: 1,
                max_attempts: 3,
                error_message: null,
              },
            ],
          }),
        })
        return
      }
      docAFinished = true
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          jobs: [
            {
              job_id: 'job-ov-a',
              document_id: 'doc-ov-a',
              job_type: 'ANALYZE',
              status: 'SUCCEEDED',
              attempt: 1,
              max_attempts: 3,
              error_message: null,
            },
          ],
        }),
      })
    } finally {
      inFlightDocA -= 1
      inFlightPolls -= 1
    }
  })

  await page.route('**/api/v1/documents/doc-ov-b/jobs', async (route) => {
    inFlightPolls += 1
    inFlightDocB += 1
    maxConcurrentPolls = Math.max(maxConcurrentPolls, inFlightPolls)
    maxConcurrentDocB = Math.max(maxConcurrentDocB, inFlightDocB)
    docBJobPolls += 1
    try {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          jobs: [
            {
              job_id: 'job-ov-b',
              document_id: 'doc-ov-b',
              job_type: 'ANALYZE',
              status: 'RUNNING',
              attempt: 1,
              max_attempts: 3,
              error_message: null,
            },
          ],
        }),
      })
    } finally {
      inFlightDocB -= 1
      inFlightPolls -= 1
    }
  })

  await page.goto('/#queue')
  await expect(page.locator('#queueTableBody')).toContainText('overlap-a.pdf')

  await poll1Started.promise
  // Upload second doc while Poll #1 is held open -> changes trackedPollKey and re-runs polling effect
  await page.locator('#pdfUploadInput').setInputFiles({
    name: 'overlap-b.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4\n%%EOF\n'),
  })
  await expect(page.locator('#queueTableBody')).toContainText('overlap-b.pdf')

  // Wait longer than a full 3.5s poll cycle while Poll #1 is still in-flight
  await page.waitForTimeout(4200)
  expect(maxConcurrentPolls).toBe(1)
  expect(docAJobPolls).toBe(1)
  expect(docBJobPolls).toBe(0)

  // Release Poll #1 -> Effect #2's timer must still fire Poll #2 (no deadlock)
  poll1Release.resolve()
  await expect(page.locator('#queueTableBody')).toContainText('Chờ duyệt PII', { timeout: 10000 })
  expect(docAJobPolls).toBeGreaterThanOrEqual(2)
  expect(docBJobPolls).toBeGreaterThanOrEqual(1)
  expect(maxConcurrentDocA).toBe(1)
  expect(maxConcurrentDocB).toBe(1)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Test C1: #retryFailedPageBtn handles 401 AuthError on /jobs by clearing PII and showing auth banner', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [401])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-retry-401',
            filename: 'retry-401.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-retry-401/review', async (route) => {
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-retry-401'
    payload.filename = 'retry-401.pdf'
    payload.reviewed_pages = { '1': false }
    payload.pages[0].quality = 'FAILED'
    payload.pages[0].warnings = ['OCR failed on page 1']
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-retry-401/pages/1/retry', async (route) => {
    const payload = makeReviewPayload(2)
    payload.document_id = 'doc-retry-401'
    payload.filename = 'retry-401.pdf'
    payload.reviewed_pages = { '1': false }
    payload.pages[0].quality = 'FAILED'
    payload.pages[0].warnings = ['OCR failed on page 1']
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-retry-401/jobs', async (route) => {
    await route.fulfill({
      status: 401,
      contentType: 'application/json',
      body: JSON.stringify({ error_code: 'TOKEN_EXPIRED', message: 'SECRET_401_TRACE' }),
    })
  })

  await page.goto('/#studio')
  await expect(page.locator('#pageErrorBanner')).toBeVisible()
  await expect(page.locator('#retryFailedPageBtn')).toBeEnabled()
  await page.locator('#retryFailedPageBtn').click()

  const banner = page.locator('#authExpiredBanner')
  await expect(banner).toBeVisible()
  await expect(banner).not.toContainText('SECRET_401_TRACE')
  await expect(page.locator('#studioSvg')).toHaveCount(0)
  await expect(page.locator('#navCountQueue')).toHaveText('0')

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Test C2: #retryFailedPageBtn recovers from 503 on /jobs, respects backend job history, and stops polling', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [503])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let jobsCalls = 0
  let reviewCalls = 0
  let retryCompleted = false

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-retry-503',
            filename: 'retry-503.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-retry-503/review', async (route) => {
    if (route.request().method() === 'GET') {
      reviewCalls += 1
    }
    const payload = makeReviewPayload(retryCompleted ? 3 : 1)
    payload.document_id = 'doc-retry-503'
    payload.filename = 'retry-503.pdf'
    if (retryCompleted) {
      payload.reviewed_pages = { '1': true }
      payload.pages[0].quality = 'OK'
    } else {
      payload.reviewed_pages = { '1': false }
      payload.pages[0].quality = 'FAILED'
      payload.pages[0].warnings = ['OCR failed on page 1']
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-retry-503/pages/1/retry', async (route) => {
    const payload = makeReviewPayload(2)
    payload.document_id = 'doc-retry-503'
    payload.filename = 'retry-503.pdf'
    payload.reviewed_pages = { '1': false }
    payload.pages[0].quality = 'FAILED'
    payload.pages[0].warnings = ['OCR failed on page 1']
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-retry-503/jobs', async (route) => {
    jobsCalls += 1
    if (jobsCalls === 1) {
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ error_code: 'SERVICE_UNAVAILABLE', message: 'Jobs unavailable' }),
      })
      return
    }
    if (jobsCalls === 2) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          jobs: [
            {
              job_id: 'job-retry-2',
              document_id: 'doc-retry-503',
              job_type: 'ANALYZE',
              status: 'RUNNING',
              attempt: 1,
              max_attempts: 3,
              error_message: null,
            },
            {
              job_id: 'job-initial-1',
              document_id: 'doc-retry-503',
              job_type: 'ANALYZE',
              status: 'SUCCEEDED',
              attempt: 1,
              max_attempts: 3,
              error_message: null,
            },
          ],
        }),
      })
      return
    }
    retryCompleted = true
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        jobs: [
          {
            job_id: 'job-retry-2',
            document_id: 'doc-retry-503',
            job_type: 'ANALYZE',
            status: 'SUCCEEDED',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
          {
            job_id: 'job-initial-1',
            document_id: 'doc-retry-503',
            job_type: 'ANALYZE',
            status: 'SUCCEEDED',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
        ],
      }),
    })
  })

  await page.goto('/#studio')
  await expect(page.locator('#pageErrorBanner')).toBeVisible()
  await page.locator('#retryFailedPageBtn').click()

  // Initial /jobs -> 503, Poll #1 -> [RUNNING, SUCCEEDED] must NOT reload Studio early
  await expect.poll(() => jobsCalls, { timeout: 8000 }).toBe(2)
  await expect(page.locator('#pageErrorBanner')).toBeVisible()
  expect(reviewCalls).toBe(1)

  // Poll #2 -> [SUCCEEDED, SUCCEEDED] reloads Studio and clears FAILED state
  await expect(page.locator('#pageErrorBanner')).toHaveCount(0, { timeout: 8000 })
  expect(reviewCalls).toBe(2)
  expect(jobsCalls).toBe(3)

  await page.waitForTimeout(4200)
  expect(jobsCalls).toBe(3)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Test C3: #retryFailedPageBtn handles fast-finishing job on immediate GET /jobs without waiting 3.5s', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page)
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let docsCalls = 0
  let reviewCalls = 0
  let jobsCalls = 0
  let retryCompleted = false

  await page.route('**/api/v1/documents', async (route) => {
    docsCalls += 1
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-retry-fast',
            filename: 'retry-fast.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-retry-fast/review', async (route) => {
    if (route.request().method() === 'GET') {
      reviewCalls += 1
    }
    const payload = makeReviewPayload(retryCompleted ? 3 : 1)
    payload.document_id = 'doc-retry-fast'
    payload.filename = 'retry-fast.pdf'
    if (retryCompleted) {
      payload.reviewed_pages = { '1': true }
      payload.pages[0].quality = 'OK'
    } else {
      payload.reviewed_pages = { '1': false }
      payload.pages[0].quality = 'FAILED'
      payload.pages[0].warnings = ['OCR failed on page 1']
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-retry-fast/pages/1/retry', async (route) => {
    retryCompleted = true
    const payload = makeReviewPayload(2)
    payload.document_id = 'doc-retry-fast'
    payload.filename = 'retry-fast.pdf'
    payload.reviewed_pages = { '1': false }
    payload.pages[0].quality = 'FAILED'
    payload.pages[0].warnings = ['OCR failed on page 1']
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-retry-fast/jobs', async (route) => {
    jobsCalls += 1
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        jobs: [
          {
            job_id: 'job-retry-fast',
            document_id: 'doc-retry-fast',
            job_type: 'ANALYZE',
            status: 'SUCCEEDED',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
          {
            job_id: 'job-initial-fast',
            document_id: 'doc-retry-fast',
            job_type: 'ANALYZE',
            status: 'SUCCEEDED',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
        ],
      }),
    })
  })

  await page.goto('/#studio')
  await expect(page.locator('#pageErrorBanner')).toBeVisible()
  await page.locator('#retryFailedPageBtn').click()

  await expect(page.locator('#pageErrorBanner')).toHaveCount(0, { timeout: 2500 })
  expect(docsCalls).toBeGreaterThanOrEqual(2)
  expect(reviewCalls).toBe(2)
  expect(jobsCalls).toBe(1)

  await page.waitForTimeout(4200)
  expect(jobsCalls).toBe(1)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Test D: Early doc switch during slow init() keeps Studio busy without empty flash and unlocks DLP auto-refresh', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page)
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  const docAReviewStarted = makeDeferred()
  const docAReviewRelease = makeDeferred()
  const docBReviewRelease = makeDeferred()
  let exportsBCalls = 0
  let verificationBCalls = 0

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-init-a',
            filename: 'doc-init-a.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
          {
            document_id: 'doc-init-b',
            filename: 'doc-init-b.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-init-a/review', async (route) => {
    docAReviewStarted.resolve()
    await docAReviewRelease.promise
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-init-a'
    payload.filename = 'doc-init-a.pdf'
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-init-b/review', async (route) => {
    await docBReviewRelease.promise
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-init-b'
    payload.filename = 'doc-init-b.pdf'
    payload.revision_status = 'LOCKED'
    payload.locked_revision = {
      revision_id: 'rev-init-b-1',
      revision_no: 1,
      document_id: 'doc-init-b',
      filename: 'doc-init-b.pdf',
      status: 'LOCKED',
      verification_status: 'PASS',
      locked_at: '2026-12-21T10:00:00Z',
      regions: payload.regions.map((r) => ({ ...r, status: 'ACCEPTED' })),
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-init-b/exports', async (route) => {
    exportsBCalls += 1
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        exports: [
          {
            export_id: 'exp-init-b-1',
            document_id: 'doc-init-b',
            revision_no: 1,
            download_url: '/api/v1/documents/doc-init-b/exports/exp-init-b-1/download',
            sha256_checksum: 'bbbb9999cccc8888',
            verification_status: 'PASS',
            created_at: '2026-12-21T10:01:00Z',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-init-b/verification', async (route) => {
    verificationBCalls += 1
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        report_id: 'rep-init-b-1',
        export_id: 'exp-init-b-1',
        document_id: 'doc-init-b',
        revision_no: 1,
        overall_status: 'PASS',
        details: { text_leaks: 0 },
        created_at: '2026-12-21T10:01:00Z',
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-init-b/jobs', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ jobs: [] }) })
  })

  await page.goto('/#queue')
  await docAReviewStarted.promise
  await page
    .locator('#view-queue tr, #view-queue article.mobile-file')
    .filter({ hasText: 'doc-init-b.pdf', visible: true })
    .locator('a[data-open="studio"]')
    .click()

  await expect(page.locator('#view-studio')).toHaveAttribute('aria-busy', 'true')
  await expect(page.locator('#view-studio')).toContainText('Đang tải hồ sơ kiểm duyệt...')
  await expect(page.locator('#view-studio')).not.toContainText('Chưa có hồ sơ nào cần kiểm duyệt.')

  docAReviewRelease.resolve()
  await expect(page.locator('#view-studio')).toHaveAttribute('aria-busy', 'true')
  await expect(page.locator('#view-studio')).not.toContainText('Chưa có hồ sơ nào cần kiểm duyệt.')

  docBReviewRelease.resolve()
  await expect(page.locator('#sampleDocSelect')).toHaveValue('doc-init-b')

  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#dlpExportMeta')).toContainText('bbbb9999cccc8888')
  await expect(page.locator('#downloadExportBtn')).toBeEnabled()
  expect(exportsBCalls).toBeGreaterThanOrEqual(1)
  expect(verificationBCalls).toBeGreaterThanOrEqual(1)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Test B5: Cross-doc 404 on download revokes deleted doc and cross-doc 401 on export clears session PII', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [401, 404])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  const downloadStarted = makeDeferred()
  const downloadRelease = makeDeferred()
  const exportStarted = makeDeferred()
  const exportRelease = makeDeferred()

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-x-a',
            filename: 'cross-a.pdf',
            status: 'REDACTED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
          {
            document_id: 'doc-x-b',
            filename: 'cross-b.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
          {
            document_id: 'doc-x-c',
            filename: 'cross-c.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/*/review', async (route) => {
    const url = route.request().url()
    const id = url.includes('doc-x-a') ? 'doc-x-a' : url.includes('doc-x-b') ? 'doc-x-b' : 'doc-x-c'
    const payload = makeReviewPayload(1)
    payload.document_id = id
    payload.filename = id === 'doc-x-a' ? 'cross-a.pdf' : id === 'doc-x-b' ? 'cross-b.pdf' : 'cross-c.pdf'
    payload.revision_status = 'LOCKED'
    payload.locked_revision = {
      revision_id: `rev-${id}-1`,
      revision_no: 1,
      document_id: id,
      filename: payload.filename,
      status: 'LOCKED',
      verification_status: id === 'doc-x-a' ? 'PASS' : null,
      locked_at: '2026-12-21T10:00:00Z',
      regions: payload.regions.map((r) => ({ ...r, status: 'ACCEPTED' })),
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/*/exports', async (route) => {
    if (route.request().method() === 'POST') {
      exportStarted.resolve()
      await exportRelease.promise
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ detail: { error_code: 'AUTH_EXPIRED', message: 'Phiên đăng nhập đã hết hạn.' } }),
      })
      return
    }
    const isDocA = route.request().url().includes('doc-x-a')
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        exports: isDocA
          ? [
              {
                export_id: 'exp-x-a-1',
                document_id: 'doc-x-a',
                revision_no: 1,
                download_url: '/api/v1/documents/doc-x-a/exports/exp-x-a-1/download',
                sha256_checksum: 'aaaa1111bbbb2222',
                verification_status: 'PASS',
                created_at: '2026-12-21T10:00:00Z',
              },
            ]
          : [],
      }),
    })
  })

  await page.route('**/api/v1/documents/*/verification', async (route) => {
    const isDocA = route.request().url().includes('doc-x-a')
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(
        isDocA
          ? {
              report_id: 'rep-x-a-1',
              export_id: 'exp-x-a-1',
              document_id: 'doc-x-a',
              revision_no: 1,
              overall_status: 'PASS',
              details: { text_leaks: 0 },
              created_at: '2026-12-21T10:00:00Z',
            }
          : null,
      ),
    })
  })

  await page.route('**/api/v1/documents/*/jobs', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ jobs: [] }) })
  })

  await page.route('**/api/v1/documents/doc-x-a/exports/exp-x-a-1/download', async (route) => {
    downloadStarted.resolve()
    await downloadRelease.promise
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({ detail: { error_code: 'DOCUMENT_NOT_FOUND', message: 'Tài liệu đã bị xóa.' } }),
    })
  })

  await page.goto('/#dlp')
  await expect(page.locator('#downloadExportBtn')).toBeEnabled()

  // Start download on doc-x-a, switch to doc-x-b before 404 DOCUMENT_NOT_FOUND resolves
  await page.locator('#downloadExportBtn').click()
  await downloadStarted.promise
  await page.locator('[data-nav="queue"]').click()
  await page
    .locator('#view-queue tr, #view-queue article.mobile-file')
    .filter({ hasText: 'cross-b.pdf', visible: true })
    .locator('a[data-open="studio"]')
    .click()
  await expect(page.locator('#sampleDocSelect')).toHaveValue('doc-x-b')

  downloadRelease.resolve()
  await page.locator('[data-nav="queue"]').click()
  await expect(page.locator('#queueTableBody')).not.toContainText('cross-a.pdf', { timeout: 6000 })
  await expect(page.locator('#queueTableBody')).toContainText('cross-b.pdf')

  // Now trigger export on doc-x-b, switch to doc-x-c before 401 AuthError resolves
  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#triggerExportBtn')).toBeEnabled()
  await page.locator('#triggerExportBtn').click()
  await exportStarted.promise
  await page.locator('[data-nav="queue"]').click()
  await page
    .locator('#view-queue tr, #view-queue article.mobile-file')
    .filter({ hasText: 'cross-c.pdf', visible: true })
    .locator('a[data-open="studio"]')
    .click()
  await expect(page.locator('#sampleDocSelect')).toHaveValue('doc-x-c')

  exportRelease.resolve()
  await expect(page.locator('#authExpiredBanner')).toBeVisible({ timeout: 6000 })
  await expect(page.locator('#view-studio')).toHaveCount(0)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})

test('Test B6: First /jobs poll with active EXPORT and historical terminal ANALYZE does not falsely reload Studio', async ({
  page,
}) => {
  const { pageErrors, unexpectedConsoleErrors } = attachRuntimeWatches(page, [503])
  await setCsrfCookie(page, 'test-csrf')
  await mockAuthenticatedMe(page)

  let reviewCalls = 0
  let jobsCalls = 0

  await page.route('**/api/v1/documents', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: [
          {
            document_id: 'doc-first-poll',
            filename: 'first-poll.pdf',
            status: 'ANALYZED',
            page_count: 1,
            processed_pages: 1,
            total_pages: 1,
            file_size_bytes: 1024,
            page_type: 'NATIVE',
          },
        ],
      }),
    })
  })

  await page.route('**/api/v1/documents/doc-first-poll/review', async (route) => {
    reviewCalls += 1
    const payload = makeReviewPayload(1)
    payload.document_id = 'doc-first-poll'
    payload.filename = 'first-poll.pdf'
    payload.revision_status = 'LOCKED'
    payload.locked_revision = {
      revision_id: 'rev-first-poll-1',
      revision_no: 1,
      document_id: 'doc-first-poll',
      filename: 'first-poll.pdf',
      status: 'LOCKED',
      verification_status: null,
      locked_at: '2026-12-21T10:00:00Z',
      regions: payload.regions.map((r) => ({ ...r, status: 'ACCEPTED' })),
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) })
  })

  await page.route('**/api/v1/documents/doc-first-poll/exports', async (route) => {
    if (route.request().method() === 'POST') {
      await route.fulfill({
        status: 202,
        contentType: 'application/json',
        body: JSON.stringify({ job_id: 'job-exp-1', revision_no: 1, reused: false }),
      })
      return
    }
    // Fail initial refreshDlpState transiently so jobsByDoc stays empty before Poll #1
    if (jobsCalls === 0) {
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ detail: { error_code: 'SERVICE_UNAVAILABLE', message: 'Busy' } }),
      })
      return
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ exports: [] }) })
  })

  await page.route('**/api/v1/documents/doc-first-poll/verification', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(null) })
  })

  await page.route('**/api/v1/documents/doc-first-poll/jobs', async (route) => {
    jobsCalls += 1
    if (jobsCalls === 1) {
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ detail: { error_code: 'SERVICE_UNAVAILABLE', message: 'Busy' } }),
      })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        jobs: [
          {
            job_id: 'job-exp-1',
            document_id: 'doc-first-poll',
            job_type: 'EXPORT',
            status: 'RUNNING',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
          {
            job_id: 'job-an-1',
            document_id: 'doc-first-poll',
            job_type: 'ANALYZE',
            status: 'SUCCEEDED',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
        ],
      }),
    })
  })

  await page.goto('/#dlp')
  await expect(page.locator('#triggerExportBtn')).toBeEnabled()
  expect(reviewCalls).toBe(1)

  await page.locator('#triggerExportBtn').click()
  await expect.poll(() => jobsCalls, { timeout: 10000 }).toBeGreaterThanOrEqual(2)
  await page.waitForTimeout(400)
  // Historical ANALYZE: SUCCEEDED alongside active EXPORT: RUNNING must NOT trigger a Studio /review reload
  expect(reviewCalls).toBe(1)

  expect(pageErrors).toEqual([])
  expect(unexpectedConsoleErrors).toEqual([])
})
