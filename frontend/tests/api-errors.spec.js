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
