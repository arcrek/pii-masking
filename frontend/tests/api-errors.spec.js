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
