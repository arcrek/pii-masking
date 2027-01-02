import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { test, expect } from '@playwright/test'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const GOLD_PDF_DIR = path.resolve(__dirname, '..', '..', 'evaluation', 'gold_suite', 'pdfs')

const ANALYZE_POLL_TIMEOUT_MS = Number(process.env.QA02_ANALYZE_TIMEOUT_MS || 150_000)
const EXPORT_POLL_TIMEOUT_MS = Number(process.env.QA02_EXPORT_TIMEOUT_MS || 120_000)
const ALLOW_PARTIAL_VERIFICATION = process.env.QA02_ALLOW_PARTIAL_VERIFICATION === '1'

const OFFICIAL_REQUIRED_CHECKS = ['VER-01', 'VER-02', 'VER-03', 'VER-04', 'VER-06']
const COMPAT_SMOKE_CHECKS = ['VER-01', 'VER-02', 'VER-03', 'VER-06']

function requireCredentials() {
  const reviewerUser = process.env.QA02_REVIEWER_USER || 'reviewer'
  const reviewerPassword =
    process.env.QA02_REVIEWER_PASSWORD || process.env.DEMO_REVIEWER_PASSWORD || ''
  const otherUser = process.env.QA02_OTHER_USER || 'demo_user'
  const otherPassword =
    process.env.QA02_OTHER_PASSWORD || process.env.DEMO_USER_PASSWORD || ''

  if (!reviewerPassword || !otherPassword) {
    throw new Error(
      'Missing live QA-02 passwords. Set QA02_REVIEWER_PASSWORD/DEMO_REVIEWER_PASSWORD and QA02_OTHER_PASSWORD/DEMO_USER_PASSWORD before running test:e2e:live.',
    )
  }

  return { reviewerUser, reviewerPassword, otherUser, otherPassword }
}

function buildTwoPageBlankPdfBuffer() {
  const objects = [
    '1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n',
    '2 0 obj\n<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>\nendobj\n',
    '3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 5 0 R /Resources << /Font << /F1 6 0 R >> >> >>\nendobj\n',
    '4 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 7 0 R /Resources << /Font << /F1 6 0 R >> >> >>\nendobj\n',
    '5 0 obj\n<< /Length 44 >>\nstream\nBT /F1 12 Tf 72 720 Td (QA02 Page One) Tj ET\nendstream\nendobj\n',
    '6 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n',
    '7 0 obj\n<< /Length 44 >>\nstream\nBT /F1 12 Tf 72 720 Td (QA02 Page Two) Tj ET\nendstream\nendobj\n',
  ]
  const chunks = ['%PDF-1.4\n']
  const offsets = [0]
  let byteLength = Buffer.byteLength(chunks[0], 'ascii')
  for (const obj of objects) {
    offsets.push(byteLength)
    chunks.push(obj)
    byteLength += Buffer.byteLength(obj, 'ascii')
  }
  const xrefStart = byteLength
  chunks.push(`xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`)
  for (let i = 1; i <= objects.length; i += 1) {
    chunks.push(`${String(offsets[i]).padStart(10, '0')} 00000 n \n`)
  }
  chunks.push(
    `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xrefStart}\n%%EOF\n`,
  )
  return Buffer.from(chunks.join(''), 'ascii')
}

function attachLiveWatches(page) {
  const pageErrors = []
  const server5xxErrors = []
  page.on('pageerror', (err) => pageErrors.push(err.message))
  page.on('response', (res) => {
    if (res.status() >= 500) {
      server5xxErrors.push(`${res.status()} ${res.url()}`)
    }
  })
  return { pageErrors, server5xxErrors }
}

async function loginUser(page, username, password, { checkSecurityHeaders = false } = {}) {
  const loginRes = await page.goto('/login/', { waitUntil: 'domcontentloaded' })
  expect(loginRes).toBeTruthy()
  expect(loginRes.ok()).toBe(true)

  if (checkSecurityHeaders) {
    const headers = loginRes.headers()
    expect((headers['cache-control'] || '').toLowerCase()).toContain('no-store')
    expect((headers['x-content-type-options'] || '').toLowerCase()).toBe('nosniff')
    expect(headers['content-security-policy'] || '').not.toBe('')
  }

  await page.locator('#username').fill(username)
  await page.locator('#password').fill(password)
  await Promise.all([
    page.waitForURL('**/#queue', { timeout: 20_000 }),
    page.locator('button[type="submit"]').click(),
  ])
  await expect(page.locator('#view-queue')).toBeVisible()
}

async function uploadPdfAndTrack(page, fileInput, createdDocIds) {
  const [uploadRes] = await Promise.all([
    page.waitForResponse(
      (res) => res.url().endsWith('/api/v1/documents') && res.request().method() === 'POST',
    ),
    page.locator('#pdfUploadInput').setInputFiles(fileInput),
  ])
  expect(uploadRes.ok()).toBe(true)
  const payload = await uploadRes.json()
  const docId = payload.document_id || payload.id
  expect(docId).toBeTruthy()
  createdDocIds.push(docId)
  return docId
}

async function waitForAnalyzedInQueue(page, filename, expectedPageType = null) {
  const row = page.locator('#queueTableBody tr').filter({ hasText: filename }).first()
  await expect(row).toBeVisible({ timeout: 20_000 })
  await expect(row).toContainText('Chờ duyệt PII', { timeout: ANALYZE_POLL_TIMEOUT_MS })
  if (expectedPageType) {
    await expect(row.locator('td').nth(1)).toContainText(expectedPageType)
  }
  return row
}

async function reviewAllPages(page, docId) {
  const indicatorText = await page.locator('#pageIndicator').innerText()
  const match = indicatorText.match(/\/\s*(\d+)/)
  const pageCount = match ? Number(match[1]) : 1

  for (let p = 1; p <= pageCount; p += 1) {
    await expect(page.locator('#pageViewStatus')).toContainText(`Đã ghi nhận xem trang ${p}`, {
      timeout: 20_000,
    })
    const unacceptedOnPage = await page
      .locator('#studioSvg [data-region-id]:not([aria-label$="Đã ẩn"])')
      .count()
    if (unacceptedOnPage > 0) {
      await Promise.all([
        page.waitForResponse(
          (res) =>
            res.url().includes(`/api/v1/documents/${docId}/review`) &&
            res.request().method() === 'PATCH' &&
            res.ok(),
        ),
        page.locator('#acceptAllBtn').click(),
      ])
    }
    if (p < pageCount) {
      await page.locator('#nextPageBtn').click()
    }
  }
  await expect(page.locator('#cntPending')).toHaveText('0')
}

async function triggerAndWaitVerification(page) {
  await expect(page.locator('#triggerExportBtn')).toBeEnabled()
  await page.locator('#triggerExportBtn').click()
  await expect(page.locator('#downloadExportBtn')).toBeEnabled({
    timeout: EXPORT_POLL_TIMEOUT_MS,
  })
}

async function assertLiveVerificationPassed(page) {
  // VER-05 is the orchestrator in app/verification/runner.py reflected by overall PASS & download readiness.
  await expect(page.locator('#dlpVerdictBanner')).toHaveClass(/pass/)
  await expect(page.locator('#downloadExportBtn')).toBeEnabled()

  const checksTable = page.locator('#dlpVerificationChecks')
  await expect(checksTable).toBeVisible()

  const rows = checksTable.locator('tbody tr[data-check-code]')
  const count = await rows.count()
  expect(count).toBeGreaterThan(0)

  const seenCodes = []
  for (let i = 0; i < count; i += 1) {
    const row = rows.nth(i)
    const code = await row.getAttribute('data-check-code')
    seenCodes.push(code)
    await expect(row).toContainText('PASS')
  }

  const requiredCodes = ALLOW_PARTIAL_VERIFICATION
    ? COMPAT_SMOKE_CHECKS
    : OFFICIAL_REQUIRED_CHECKS

  if (ALLOW_PARTIAL_VERIFICATION) {
    console.warn(
      '[QA-02 COMPATIBILITY SMOKE MODE] QA02_ALLOW_PARTIAL_VERIFICATION=1 active: skipping strict VER-04 requirement. Official QA-02 status remains BLOCKED/PENDING.',
    )
  }

  for (const requiredCode of requiredCodes) {
    expect(seenCodes).toContain(requiredCode)
  }
}

async function assertDownloadedPdfValid(page) {
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.locator('#downloadExportBtn').click(),
  ])
  const filePath = await download.path()
  expect(filePath).toBeTruthy()
  const bytes = fs.readFileSync(filePath)
  expect(bytes.length).toBeGreaterThan(0)
  expect(bytes.subarray(0, 5).toString('ascii')).toBe('%PDF-')
}

async function cleanupDocuments(page, createdDocIds) {
  if (createdDocIds.length === 0) return
  const cookies = await page.context().cookies()
  const csrf = cookies.find((c) => c.name === 'csrf_token')?.value
  for (const docId of [...createdDocIds]) {
    try {
      await page.request.delete(`/api/v1/documents/${encodeURIComponent(docId)}`, {
        headers: csrf ? { 'X-CSRF-Token': csrf } : {},
      })
    } catch {
      // Best-effort cleanup in finally
    }
  }
}

test('QA-02 Ca 1: Native bilingual PDF (Accept All, Manual Draw, Reject persistence, Lock, Export & Verification)', async ({
  page,
}) => {
  const { reviewerUser, reviewerPassword } = requireCredentials()
  const { pageErrors, server5xxErrors } = attachLiveWatches(page)
  const createdDocIds = []

  try {
    await loginUser(page, reviewerUser, reviewerPassword, { checkSecurityHeaders: true })
    const pdfPath = path.join(GOLD_PDF_DIR, 'GOLD-NATIVE-VN-01.pdf')
    const docId = await uploadPdfAndTrack(page, pdfPath, createdDocIds)

    const row = await waitForAnalyzedInQueue(page, 'GOLD-NATIVE-VN-01.pdf')
    await row.locator('a[data-open="studio"]').click()
    await expect(page.locator('#studioSvg')).toBeVisible()
    await expect(page.locator('#pdfSheetRotator img.pdf-page-image')).toHaveCount(1)
    await expect(page.locator('#pageViewStatus')).toContainText('Đã ghi nhận xem trang 1', {
      timeout: 20_000,
    })

    // Draw 1 manual region (FE-09)
    await page.locator('#drawModeBtn').click()
    const svgBox = await page.locator('#studioSvg').boundingBox()
    expect(svgBox).toBeTruthy()
    await Promise.all([
      page.waitForResponse(
        (res) =>
          res.url().includes(`/api/v1/documents/${docId}/review`) &&
          res.request().method() === 'PATCH' &&
          res.ok(),
      ),
      (async () => {
        await page.mouse.move(svgBox.x + 60, svgBox.y + 80)
        await page.mouse.down()
        await page.mouse.move(svgBox.x + 170, svgBox.y + 120)
        await page.mouse.up()
      })(),
    ])

    await reviewAllPages(page, docId)

    // After reviewAllPages (which sets all regions on page to accepted), reject 1 auto region before Locking
    const entityRows = page.locator('#entityList button[data-entity-row]')
    const rowCount = await entityRows.count()
    let rejectedAutoRegion = false
    for (let i = 0; i < rowCount; i += 1) {
      await entityRows.nth(i).click()
      const keepText = (await page.locator('#keepField').innerText()).trim()
      if (!keepText.includes('Xóa')) {
        await Promise.all([
          page.waitForResponse(
            (res) =>
              res.url().includes(`/api/v1/documents/${docId}/review`) &&
              res.request().method() === 'PATCH' &&
              res.ok(),
          ),
          page.locator('#keepField').click(),
        ])
        rejectedAutoRegion = true
        break
      }
    }
    expect(rejectedAutoRegion).toBe(true)
    expect(Number((await page.locator('#cntRejected').innerText()).trim())).toBeGreaterThanOrEqual(1)

    // Verify Backend API persisted uppercase REJECTED + ACCEPTED/MANUAL before locking
    const rawReviewRes = await page.request.get(`/api/v1/documents/${encodeURIComponent(docId)}/review`)
    expect(rawReviewRes.ok()).toBe(true)
    const rawReviewJson = await rawReviewRes.json()
    const rawStatuses = (rawReviewJson.regions || []).map((r) => String(r.status || ''))
    expect(rawStatuses).toContain('REJECTED')
    expect(rawStatuses.some((s) => s === 'ACCEPTED' || s === 'MANUAL')).toBe(true)

    await expect(page.locator('#lockRevisionBtn')).toBeEnabled()
    await page.locator('#lockRevisionBtn').click()
    await expect(page.locator('#view-dlp')).toBeVisible()

    await triggerAndWaitVerification(page)
    await assertLiveVerificationPassed(page)
    await assertDownloadedPdfValid(page)

    expect(pageErrors).toEqual([])
    expect(server5xxErrors).toEqual([])
  } finally {
    await cleanupDocuments(page, createdDocIds)
  }
})

test('QA-02 Ca 2: Scanned PDF waits for ANALYZED before SCANNED assertion, Lock, Export & Verification', async ({
  page,
}) => {
  const { reviewerUser, reviewerPassword } = requireCredentials()
  const { pageErrors, server5xxErrors } = attachLiveWatches(page)
  const createdDocIds = []

  try {
    await loginUser(page, reviewerUser, reviewerPassword)
    const pdfPath = path.join(GOLD_PDF_DIR, 'GOLD-SCAN-VN-01.pdf')
    const docId = await uploadPdfAndTrack(page, pdfPath, createdDocIds)

    const row = await waitForAnalyzedInQueue(page, 'GOLD-SCAN-VN-01.pdf', 'SCANNED')
    await row.locator('a[data-open="studio"]').click()
    await expect(page.locator('#studioSvg')).toBeVisible()

    await reviewAllPages(page, docId)
    await expect(page.locator('#lockRevisionBtn')).toBeEnabled()
    await page.locator('#lockRevisionBtn').click()
    await expect(page.locator('#view-dlp')).toBeVisible()

    await triggerAndWaitVerification(page)
    await assertLiveVerificationPassed(page)
    await assertDownloadedPdfValid(page)

    expect(pageErrors).toEqual([])
    expect(server5xxErrors).toEqual([])
  } finally {
    await cleanupDocuments(page, createdDocIds)
  }
})

test('QA-02 Ca 3: Mixed PDF waits for ANALYZED before MIXED assertion, safe OCR-08 check, Export & Verification', async ({
  page,
}) => {
  const { reviewerUser, reviewerPassword } = requireCredentials()
  const { pageErrors, server5xxErrors } = attachLiveWatches(page)
  const createdDocIds = []

  try {
    await loginUser(page, reviewerUser, reviewerPassword)
    const pdfPath = path.join(GOLD_PDF_DIR, 'GOLD-MIXED-VN-01.pdf')
    const docId = await uploadPdfAndTrack(page, pdfPath, createdDocIds)

    const row = await waitForAnalyzedInQueue(page, 'GOLD-MIXED-VN-01.pdf', 'MIXED')
    await row.locator('a[data-open="studio"]').click()
    await expect(page.locator('#studioSvg')).toBeVisible()

    await reviewAllPages(page, docId)
    await expect(page.locator('#lockRevisionBtn')).toBeEnabled()
    await page.locator('#lockRevisionBtn').click()
    await expect(page.locator('#view-dlp')).toBeVisible()

    await triggerAndWaitVerification(page)
    await assertLiveVerificationPassed(page)
    await assertDownloadedPdfValid(page)

    expect(pageErrors).toEqual([])
    expect(server5xxErrors).toEqual([])
  } finally {
    await cleanupDocuments(page, createdDocIds)
  }
})

test('QA-02 Ca 4: Multi-page Lock Gate, strict 403 cross-account RBAC (Read+Write) & inline Delete', async ({
  page,
  browser,
}) => {
  const { reviewerUser, reviewerPassword, otherUser, otherPassword } = requireCredentials()
  const { pageErrors, server5xxErrors } = attachLiveWatches(page)
  const createdDocIds = []

  let otherContext = null
  try {
    await loginUser(page, reviewerUser, reviewerPassword)
    const filename = 'qa02-two-page-lock-rbac.pdf'
    const docId = await uploadPdfAndTrack(
      page,
      { name: filename, mimeType: 'application/pdf', buffer: buildTwoPageBlankPdfBuffer() },
      createdDocIds,
    )

    const row = await waitForAnalyzedInQueue(page, filename)
    await row.locator('a[data-open="studio"]').click()
    await expect(page.locator('#pageIndicator')).toHaveText('Trang 1 / 2')

    // Page 2 unviewed must keep Lock Gate disabled
    await expect(page.locator('#pageViewStatus')).toContainText('Đã ghi nhận xem trang 1')
    await expect(page.locator('#lockRevisionBtn')).toBeDisabled()
    await expect(page.locator('#lockGateReason')).toContainText(/trang 2/i)

    await reviewAllPages(page, docId)
    await expect(page.locator('#lockRevisionBtn')).toBeEnabled()
    await page.locator('#lockRevisionBtn').click()
    await triggerAndWaitVerification(page)

    const exportsRes = await page.request.get(`/api/v1/documents/${encodeURIComponent(docId)}/exports`)
    expect(exportsRes.ok()).toBe(true)
    const exportsJson = await exportsRes.json()
    const exportId = exportsJson.exports?.[0]?.export_id
    expect(exportId).toBeTruthy()

    // Cross-account RBAC check while doc & export exist
    otherContext = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const otherPage = await otherContext.newPage()
    await loginUser(otherPage, otherUser, otherPassword)
    await expect(otherPage.locator('#queueTableBody')).not.toContainText(filename)

    const otherCookies = await otherContext.cookies()
    const otherCsrf = otherCookies.find((c) => c.name === 'csrf_token')?.value
    expect(otherCsrf).toBeTruthy()

    for (const getPath of [
      `/api/v1/documents/${encodeURIComponent(docId)}/review`,
      `/api/v1/documents/${encodeURIComponent(docId)}/exports`,
      `/api/v1/documents/${encodeURIComponent(docId)}/exports/${encodeURIComponent(exportId)}/download`,
      `/api/v1/documents/${encodeURIComponent(docId)}/verification`,
      `/api/v1/documents/${encodeURIComponent(docId)}/jobs`,
      `/api/v1/documents/${encodeURIComponent(docId)}/pages/1/preview`,
    ]) {
      const r = await otherPage.request.get(getPath)
      expect(r.status(), `GET ${getPath} must be 403`).toBe(403)
    }

    const csrfHeaders = { 'X-CSRF-Token': otherCsrf }
    const patchRes = await otherPage.request.patch(
      `/api/v1/documents/${encodeURIComponent(docId)}/review`,
      {
        headers: csrfHeaders,
        data: { expected_revision_no: 1, reviewed_pages: { '1': true }, regions: [] },
      },
    )
    expect(patchRes.status()).toBe(403)

    const lockRes = await otherPage.request.post(
      `/api/v1/documents/${encodeURIComponent(docId)}/review/lock`,
      { headers: csrfHeaders, data: { expected_revision_no: 1 } },
    )
    expect(lockRes.status()).toBe(403)

    const exportRes = await otherPage.request.post(
      `/api/v1/documents/${encodeURIComponent(docId)}/exports`,
      { headers: csrfHeaders, data: { revision_no: 1, idempotency_key: 'rbac-probe' } },
    )
    expect(exportRes.status()).toBe(403)

    const deleteRes = await otherPage.request.delete(
      `/api/v1/documents/${encodeURIComponent(docId)}`,
      { headers: csrfHeaders },
    )
    expect(deleteRes.status()).toBe(403)

    await otherContext.close()
    otherContext = null

    // Back in reviewer session -> inline delete FE-12 -> 404 on /review
    await page.locator('[data-nav="queue"]').click()
    await page.locator(`[data-delete="${docId}"]`).filter({ visible: true }).click()
    await page.locator(`[data-confirm-delete="${docId}"]`).filter({ visible: true }).click()
    await expect(page.locator('#queueTableBody')).not.toContainText(filename)

    const afterDeleteRes = await page.request.get(`/api/v1/documents/${encodeURIComponent(docId)}/review`)
    expect(afterDeleteRes.status()).toBe(404)

    expect(pageErrors).toEqual([])
    expect(server5xxErrors).toEqual([])
  } finally {
    if (otherContext) await otherContext.close().catch(() => {})
    await cleanupDocuments(page, createdDocIds)
  }
})
