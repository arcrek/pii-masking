import { expect, test } from '@playwright/test'
import { readFile } from 'node:fs/promises'

async function readManifest(page) {
  const downloadEvent = page.waitForEvent('download')
  await page.locator('#downloadManifestBtn').click()
  const download = await downloadEvent
  return JSON.parse(await readFile(await download.path(), 'utf8'))
}

async function approveAndLockSampleDoc(page) {
  // Accept all pending on Page 1 and visit every page to auto-record visual review
  await page.locator('#pageIndicator').waitFor()
  const pageText = await page.locator('#pageIndicator').innerText()
  const totalPages = Number(pageText.match(/\/\s*(\d+)/)[1])
  for (let p = 1; p <= totalPages; p++) {
    await expect(page.locator('#pageIndicator')).toContainText(`${p} / ${totalPages}`)
    if (p === 1) {
      const pendingCount = Number(await page.locator('#cntPending').innerText())
      if (pendingCount > 0) {
        await page.locator('#acceptAllBtn').click()
      }
    }
    await expect(page.locator('#pageViewStatus')).toContainText(`Đã ghi nhận xem trang ${p}`)
    if (p < totalPages) {
      await page.locator('#nextPageBtn').click()
    }
  }
  await expect(page.locator('#lockRevisionBtn')).toBeEnabled()
  await page.locator('#lockRevisionBtn').click()
}

test('landing, login, sample and browser history', async ({ page }) => {
  const requestedImages = []
  page.on('request', request => {
    if (request.resourceType() === 'image') requestedImages.push(request.url())
  })
  await page.goto('/')
  expect(requestedImages.some(url => url.includes('queue-cover'))).toBe(false)
  await page.getByRole('button', { name: 'Bản gốc' }).click()
  await expect(page.locator('#lp-demo')).toContainText('an@example.com')
  await page.getByRole('button', { name: 'Đã ẩn' }).click()
  await expect(page.locator('#lp-demo')).toContainText('Email 04')

  await page.getByRole('link', { name: 'Đăng nhập' }).click()
  await expect(page.locator('#username')).toBeVisible()
  await page.goBack()
  await page.getByRole('link', { name: /Trải nghiệm Studio/ }).click()
  await expect(page.locator('#view-studio')).toBeVisible()
  await page.locator('[data-nav="queue"]').click()
  await page.goBack()
  await expect(page.locator('#view-studio')).toBeVisible()
  await page.goForward()
  await expect(page.locator('#view-queue')).toBeVisible()
  for (const route of ['queue', 'studio', 'policy', 'dlp']) {
    await page.goto('/#' + route)
    await page.reload()
    await expect(page.locator('#view-' + route)).toBeVisible()
  }
})

test('PDF upload and status/search filters render filenames as text', async ({ page }) => {
  await page.goto('/#queue')
  const filename = '<b>contract.pdf'
  await page.locator('#pdfUploadInput').setInputFiles({
    name: filename, mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4\n%%EOF'),
  })
  const search = page.locator('#queueSearchInput')
  await search.fill('contract')
  await expect(page.getByText(filename, { exact: true }).filter({ visible: true })).toBeVisible()
  await page.locator('[data-status="processing"]').click()
  await expect(page.getByText(filename, { exact: true }).filter({ visible: true })).toHaveCount(0)
  await expect(page.getByText(/không (?:tìm thấy|có) tài liệu/i).filter({ visible: true })).toBeVisible()
})

test('queue retry uses the error page and verified documents open DLP', async ({ page }) => {
  await page.goto('/#queue')
  const retry = page.getByRole('button', { name: /Thử lại trang (\d+)/ })
  const pageNumber = (await retry.innerText()).match(/\d+/)[0]
  await expect(page.getByText(/nghiêng.*OCR/i).filter({ visible: true })).toBeVisible()
  await retry.click()
  await expect(page.locator('#toastRegion')).toContainText('trang ' + pageNumber)
  await expect(retry).toHaveCount(0)
  await expect(page.getByText(/nghiêng.*OCR/i).filter({ visible: true })).toHaveCount(0)
  await page.locator('[data-open="dlp"]').filter({ visible: true }).click()
  await expect(page.locator('#view-dlp')).toBeVisible()
})

test('hide, unhide and draw keep Studio and Queue totals consistent', async ({ page }) => {
  await page.goto('/#studio')
  const count = page.locator('#cntAccepted')
  const initial = Number(await count.innerText())
  await page.locator('#hideField').click()
  await expect(count).toHaveText(String(initial + 1))
  await page.locator('[data-nav="queue"]').click()
  await expect(page.locator('#kpiSealedCount')).toHaveText(String(initial + 1))
  await page.locator('[data-nav="studio"]').click()
  await page.locator('#keepField').click()
  await expect(count).toHaveText(String(initial))

  const draw = page.locator('#drawModeBtn')
  await draw.click()
  await page.keyboard.press('Escape')
  await expect(draw).toHaveAttribute('aria-pressed', 'false')
  await draw.click()
  await page.locator('[data-nav="queue"]').click()
  await page.locator('[data-nav="studio"]').click()
  await expect(draw).toHaveAttribute('aria-pressed', 'false')
  await draw.click()
  const svg = page.locator('#studioSvg')
  await svg.scrollIntoViewIfNeeded()
  const box = await svg.boundingBox()
  const x = box.x + box.width * 0.3
  const y = box.y + box.height * 0.4
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + box.width * 0.12, y + box.height * 0.1, { steps: 4 })
  await page.mouse.up()
  await expect(count).toHaveText(String(initial + 1))
  await expect(page.locator('#keepField')).toContainText('Xóa vùng che')
  await page.locator('#keepField').click()
  await expect(count).toHaveText(String(initial))
})

test('DLP gates the revision manifest on its current verdict', async ({ page }) => {
  await page.goto('/#studio')
  await approveAndLockSampleDoc(page)
  const revision = await page.locator('#dlpRevisionLabel').innerText()
  const exportButton = page.locator('#downloadManifestBtn')
  await page.locator('#dlpFailBtn').click()
  await expect(exportButton).toBeDisabled()
  await page.locator('#dlpPassBtn').click()
  const manifest = await readManifest(page)
  expect(manifest.revision).toBe(revision)
  expect(manifest.acceptedEntities.length).toBeGreaterThan(0)
  await page.locator('#dlpFailBtn').click()
  await expect(exportButton).toBeDisabled()
})

test('editing Studio after locking supersedes prior export until the next lock', async ({ page }) => {
  await page.goto('/#studio')
  await approveAndLockSampleDoc(page)
  const locked = await readManifest(page)

  // Edit a region in Studio after locking -> prior revision becomes SUPERSEDED
  await page.locator('[data-nav="studio"]').click()
  await page.locator('[data-entity-row="ent-01"]').click()
  await page.locator('#keepField').click()
  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#dlpSupersededBanner')).toBeVisible()
  await expect(page.locator('#downloadManifestBtn')).toBeDisabled()

  // Re-accept or leave rejected (0 pending), confirm Page 1 again if needed, and re-lock
  await page.locator('[data-nav="studio"]').click()
  await page.locator('[data-entity-row="ent-01"]').click()
  await page.locator('#hideField').click()
  await page.locator('#lockRevisionBtn').click()
  const updated = await readManifest(page)
  expect(updated.revision).not.toBe(locked.revision)
  expect(updated.acceptedEntities).toHaveLength(locked.acceptedEntities.length)
})

test('motion preference and policy switches', async ({ page }) => {
  await page.goto('/')
  const motion = page.locator('#lp-motion')
  await motion.click()
  await page.reload()
  await expect(motion).toHaveAttribute('aria-pressed', 'false')
  await motion.click()
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.locator('.lp-paper').hover()
  await expect(page.locator('.lp-watermark.is-visible')).toHaveCount(0)

  await page.goto('/#policy')
  const policySwitch = page.getByRole('switch').first()
  const track = policySwitch.locator('.switch-track')
  expect(await track.evaluate(element =>
    parseFloat(getComputedStyle(element).borderTopLeftRadius) >= element.clientHeight / 2,
  )).toBe(true)
  const initial = await policySwitch.getAttribute('aria-checked')
  await policySwitch.click()
  await expect(policySwitch).toHaveAttribute('aria-checked', String(initial !== 'true'))
  for (const [input, saved] of [['0', '5'], ['241', '240'], ['', '30']]) {
    await page.locator('#ttlInput').fill(input)
    await page.locator('#savePolicyBtn').click()
    await expect(page.locator('#ttlInput')).toHaveValue(saved)
  }
  await page.locator('#ttlInput').fill('45')
  await page.locator('#savePolicyBtn').click()
  await page.locator('[data-nav="queue"]').click()
  await expect(page.locator('#kpiRetention')).toHaveText('45 phút')
})

test('multi-page navigation, empty-state safety, category stamp, and 4th failed sample', async ({ page }) => {
  await page.goto('/#studio')
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 1 / 3')

  // Genuine multi-line ADDRESS region has 2 rect overlays
  await expect(page.locator('[data-region-id="ent-06"] rect')).toHaveCount(2)

  // Category-accurate stamp label for PERSON (ent-01)
  await page.locator('#hideField').click()
  await expect(page.locator('#detailValue')).toHaveText('Họ tên 01')

  // Page 2: handwriting (0 auto regions, warning strip, disabled actions, no crash)
  await page.locator('#nextPageBtn').click()
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 2 / 3')
  await expect(page.locator('#pageWarningBanner')).toContainText(/chữ viết tay/i)
  await expect(page.locator('#fieldLayer .sheet-field')).toHaveCount(0)
  await expect(page.locator('#hideField')).toBeDisabled()

  // Page 3: 0-PII blank page, draw manual region and delete sole manual region safely
  await page.locator('#nextPageBtn').click()
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 3 / 3')
  await page.locator('#drawModeBtn').click()
  const svg = page.locator('#studioSvg')
  await svg.scrollIntoViewIfNeeded()
  const box = await svg.boundingBox()
  await page.mouse.move(box.x + box.width * 0.25, box.y + box.height * 0.3)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * 0.45, box.y + box.height * 0.42, { steps: 4 })
  await page.mouse.up()
  await expect(page.locator('#detailName')).toHaveText('Vùng thủ công')
  await page.locator('#keepField').click()
  await expect(page.locator('#detailName')).toHaveText('Chưa chọn vùng nào')
  await expect(page.locator('#hideField')).toBeDisabled()
  await expect(page.locator('#keepField')).toBeDisabled()

  // Switch to 4th failed sample document
  await page.locator('#sampleDocSelect').selectOption('failed-page-vn')
  await expect(page.locator('#pageErrorBanner')).toContainText(/OCR/i)
})

test('rotated 90 sample, zoom 50%-300%, 4-angle coordinate round-trip <= 2pt, and non-inverted resize', async ({ page }) => {
  await page.goto('/#studio')
  await page.locator('#sampleDocSelect').selectOption('rotated-90-vn')
  const svg = page.locator('#studioSvg')
  await expect(svg).toHaveAttribute('viewBox', '0 0 841.9 595.3')

  // Zoom controls 50%..300% and verify no unreachable left clipping
  await page.locator('#zoomOutBtn').click()
  await expect(page.locator('#zoomLevel')).toHaveText('75%')
  await page.locator('#zoomResetBtn').click()
  await expect(page.locator('#zoomLevel')).toHaveText('100%')
  await page.locator('#zoomInBtn').click()
  await page.locator('#zoomInBtn').click()
  await page.locator('#zoomInBtn').click()
  await page.locator('#zoomInBtn').click()
  await expect(page.locator('#zoomLevel')).toHaveText('200%')
  const scrollMetrics = await page.locator('.studio-canvas-scroll').evaluate((el) => {
    const frame = document.getElementById('pdfSheetFrame').getBoundingClientRect()
    const scrollRect = el.getBoundingClientRect()
    return { scrollLeft: el.scrollLeft, frameLeft: frame.left, scrollRectLeft: scrollRect.left }
  })
  expect(scrollMetrics.scrollLeft).toBe(0)
  expect(scrollMetrics.frameLeft).toBeGreaterThanOrEqual(scrollMetrics.scrollRectLeft - 1)
  await page.locator('#zoomResetBtn').click()

  // Switch to clean Page 3 for 4-rotation manual draw round-trip verification
  await page.locator('#sampleDocSelect').selectOption('sample-multipage-vn')
  await page.locator('#nextPageBtn').click()
  await page.locator('#nextPageBtn').click()
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 3 / 3')

  const W = 595.3
  const H = 841.9
  for (const rot of [0, 90, 180, 270]) {
    if (rot > 0) await page.locator('#rotateViewBtn').click()
    await expect(page.locator('#rotateViewBtn')).toContainText(`Xoay ${rot}°`)
    await page.locator('#drawModeBtn').click()
    await svg.scrollIntoViewIfNeeded()
    const box = await svg.boundingBox()
    const p1 = { x: box.x + box.width * 0.28, y: box.y + box.height * 0.32 }
    const p2 = { x: box.x + box.width * 0.56, y: box.y + box.height * 0.48 }

    function expectedPdfPoint(pt) {
      const nx = (pt.x - box.x) / box.width
      const ny = (pt.y - box.y) / box.height
      if (rot === 0) return [nx * W, ny * H]
      if (rot === 90) return [ny * W, (1 - nx) * H]
      if (rot === 180) return [(1 - nx) * W, (1 - ny) * H]
      return [(1 - ny) * W, nx * H]
    }
    const [ex0, ey0] = expectedPdfPoint(p1)
    const [ex1, ey1] = expectedPdfPoint(p2)
    const expRect = [Math.min(ex0, ex1), Math.min(ey0, ey1), Math.max(ex0, ex1), Math.max(ey0, ey1)]

    await page.mouse.move(p1.x, p1.y)
    await page.mouse.down()
    await page.mouse.move(p2.x, p2.y, { steps: 5 })
    await page.mouse.up()

    const parsed = await page
      .locator('#fieldLayer .manual-drag-target .region-box')
      .first()
      .evaluate((el) => {
        const x0 = parseFloat(el.getAttribute('x'))
        const y0 = parseFloat(el.getAttribute('y'))
        const w = parseFloat(el.getAttribute('width'))
        const h = parseFloat(el.getAttribute('height'))
        return [x0, y0, x0 + w, y0 + h]
      })
    expect(parsed).toHaveLength(4)
    for (let i = 0; i < 4; i++) {
      expect(Math.abs(parsed[i] - expRect[i])).toBeLessThanOrEqual(2.0)
    }
    expect(parsed[0]).toBeGreaterThanOrEqual(0)
    expect(parsed[1]).toBeGreaterThanOrEqual(0)
    expect(parsed[2]).toBeLessThanOrEqual(W)
    expect(parsed[3]).toBeLessThanOrEqual(H)
  }

  // Drag SE resize handle past NW corner and verify non-inverted >= 12x8 clamp
  const seHandle = page.locator('[data-handle="se"]')
  await seHandle.scrollIntoViewIfNeeded()
  const hBox = await seHandle.boundingBox()
  await page.mouse.move(hBox.x + hBox.width / 2, hBox.y + hBox.height / 2)
  await page.mouse.down()
  await page.mouse.move(hBox.x - 250, hBox.y - 250, { steps: 6 })
  await page.mouse.up()

  const [rx0, ry0, rx1, ry1] = await page
    .locator('#fieldLayer .manual-drag-target .region-box')
    .first()
    .evaluate((el) => {
      const x0 = parseFloat(el.getAttribute('x'))
      const y0 = parseFloat(el.getAttribute('y'))
      const w = parseFloat(el.getAttribute('width'))
      const h = parseFloat(el.getAttribute('height'))
      return [x0, y0, x0 + w, y0 + h]
    })
  expect(rx1 - rx0).toBeGreaterThanOrEqual(12)
  expect(ry1 - ry0).toBeGreaterThanOrEqual(8)
  expect(rx0).toBeLessThan(rx1)
  expect(ry0).toBeLessThan(ry1)
})

test('DLP manifest exports visualRects, pageNumber, uncalibrated score, and zero raw PII text', async ({ page }) => {
  await page.goto('/#studio')
  await approveAndLockSampleDoc(page)

  const manifest = await readManifest(page)
  const addressEntry = manifest.acceptedEntities.find((item) => item.id === 'ent-06')
  expect(addressEntry).toBeTruthy()
  expect(addressEntry.pageNumber).toBe(1)
  expect(addressEntry.canonicalGroup).toBe('ADDRESS')
  expect(addressEntry.isCalibratedProbability).toBe(false)
  expect(typeof addressEntry.score).toBe('number')
  expect(addressEntry.conf).toBeUndefined()
  expect(addressEntry.visualRects).toHaveLength(2)

  const rawJson = JSON.stringify(manifest)
  for (const pii of ['Văn Hùng Nguyễn', 'VN80K1234C', 'van.hung.10@congtyvn.vn', '128 Nguyễn Thị Minh Khai']) {
    expect(rawJson).not.toContain(pii)
  }
})

test('all 4 sample docs load 5 PNG images cleanly with zero console/page errors and persist active doc across tabs', async ({ page }) => {
  const errors = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') errors.push('console: ' + msg.text())
  })
  page.on('pageerror', (err) => errors.push('pageerror: ' + err.message))

  await page.goto('/#studio')
  async function expectLoadedImage() {
    const img = page.locator('.pdf-page-image')
    await expect(img).toBeVisible()
    const dims = await img.evaluate((el) => ({
      complete: el.complete,
      naturalWidth: el.naturalWidth,
      naturalHeight: el.naturalHeight,
    }))
    expect(dims.complete).toBe(true)
    expect(dims.naturalWidth).toBeGreaterThan(0)
    return dims
  }

  await expectLoadedImage()
  await page.locator('#nextPageBtn').click()
  await expectLoadedImage()
  await page.locator('#nextPageBtn').click()
  await expectLoadedImage()

  await page.locator('#sampleDocSelect').selectOption('rotated-90-vn')
  const rotDims = await expectLoadedImage()
  expect(rotDims.naturalWidth).toBeGreaterThan(rotDims.naturalHeight)

  await page.locator('#sampleDocSelect').selectOption('mixed-stamped-vn')
  await expect(page.locator('#pageWarningBanner')).toContainText(/OCR ẩn/i)
  await expectLoadedImage()

  await page.locator('#sampleDocSelect').selectOption('failed-page-vn')
  await expect(page.locator('.page-warning-strip--danger')).toBeVisible()
  await expectLoadedImage()

  await page.locator('#sampleDocSelect').selectOption('rotated-90-vn')
  const beforeAccepted = Number(await page.locator('#cntAccepted').innerText())
  await page.locator('#hideField').click()
  await expect(page.locator('#cntAccepted')).toHaveText(String(beforeAccepted + 1))

  await page.locator('[data-nav="queue"]').click()
  await expect(page.locator('#kpiSealedCount')).toHaveText(String(beforeAccepted + 1))

  await page.locator('[data-nav="studio"]').click()
  await expect(page.locator('#sampleDocSelect')).toHaveValue('rotated-90-vn')
  await expect(page.locator('#cntAccepted')).toHaveText(String(beforeAccepted + 1))
  expect(errors).toEqual([])
})

test('manual region body drag moves within bounds, zoom 50%-300% disables at limits, and acceptAll affects current page only', async ({ page }) => {
  await page.goto('/#studio')

  // Zoom limits 50%..300%
  await page.locator('#zoomOutBtn').click()
  await page.locator('#zoomOutBtn').click()
  await expect(page.locator('#zoomLevel')).toHaveText('50%')
  await expect(page.locator('#zoomOutBtn')).toBeDisabled()
  await page.locator('#zoomResetBtn').click()
  for (let i = 0; i < 8; i++) {
    await page.locator('#zoomInBtn').click()
  }
  await expect(page.locator('#zoomLevel')).toHaveText('300%')
  await expect(page.locator('#zoomInBtn')).toBeDisabled()
  await page.locator('#zoomResetBtn').click()
  await expect(page.locator('#zoomLevel')).toHaveText('100%')

  // Draw manual region on Page 3 and drag body
  await page.locator('#nextPageBtn').click()
  await page.locator('#nextPageBtn').click()
  await page.locator('#drawModeBtn').click()
  const svg = page.locator('#studioSvg')
  await svg.scrollIntoViewIfNeeded()
  const svgBox = await svg.boundingBox()
  await page.mouse.move(svgBox.x + svgBox.width * 0.2, svgBox.y + svgBox.height * 0.25)
  await page.mouse.down()
  await page.mouse.move(svgBox.x + svgBox.width * 0.42, svgBox.y + svgBox.height * 0.36, { steps: 4 })
  await page.mouse.up()

  const readRect = async () =>
    page
      .locator('#fieldLayer .manual-drag-target .region-box')
      .first()
      .evaluate((el) => [
        parseFloat(el.getAttribute('x')),
        parseFloat(el.getAttribute('y')),
        parseFloat(el.getAttribute('width')),
        parseFloat(el.getAttribute('height')),
      ])

  const [x0, y0, w0, h0] = await readRect()
  const rBox = await page.locator('#fieldLayer .manual-drag-target .region-box').first().boundingBox()
  const cx = rBox.x + rBox.width / 2
  const cy = rBox.y + rBox.height / 2
  await page.mouse.move(cx, cy)
  await page.mouse.down()
  await page.mouse.move(cx + 45, cy + 35, { steps: 5 })
  await page.mouse.up()

  const [mx0, my0, mw, mh] = await readRect()
  expect(mx0).toBeGreaterThan(x0 + 5)
  expect(my0).toBeGreaterThan(y0 + 5)
  expect(Math.abs(mw - w0)).toBeLessThanOrEqual(1.5)
  expect(Math.abs(mh - h0)).toBeLessThanOrEqual(1.5)
  expect(mx0).toBeGreaterThanOrEqual(0)
  expect(my0).toBeGreaterThanOrEqual(0)
  expect(mx0 + mw).toBeLessThanOrEqual(595.3)
  expect(my0 + mh).toBeLessThanOrEqual(841.9)

  // acceptAll affects current page only
  await page.locator('#prevPageBtn').click()
  await page.locator('#prevPageBtn').click()
  expect(Number(await page.locator('#cntPending').innerText())).toBeGreaterThan(0)
  await page.locator('#acceptAllBtn').click()
  await expect(page.locator('#toastRegion')).toContainText('trang 1')
  await expect(page.locator('#cntPending')).toHaveText('0')
  await page.locator('#nextPageBtn').click()
  await page.locator('#nextPageBtn').click()
  await expect(page.locator('#fieldLayer .sheet-field')).toHaveCount(1)
})

test('6-group filtering, uncalibrated score (no %), attribution, cross-page jump, and empty filter safety', async ({ page }) => {
  await page.goto('/#studio')

  // Uncalibrated score never uses % probability formatting
  await expect(page.locator('#detailSource')).toContainText('Điểm tham khảo: 0.96')
  await expect(page.locator('#detailSource')).toContainText('chưa chuẩn hóa xác suất')
  expect(await page.locator('#detailSource').innerText()).not.toContain('%')
  await expect(page.locator('#detailAttribution')).toContainText(/AI/i)

  // All 6 canonical group chips present and filter cleanly
  for (const group of ['PERSON', 'EMAIL', 'PHONE', 'ADDRESS', 'DATE', 'ID_NUMBER']) {
    await expect(page.locator(`[data-group="${group}"]`)).toBeVisible()
  }
  await page.locator('[data-group="ID_NUMBER"]').click()
  await expect(page.locator('#entityList [data-entity-row]')).toHaveCount(3)
  await expect(page.locator('#detailName')).toContainText('CCCD')

  // Empty filter (MANUAL on doc with 0 manual regions) -> safe null state, no crash
  await page.locator('[data-group="MANUAL"]').click()
  await expect(page.locator('#entityListEmpty')).toBeVisible()
  await expect(page.locator('#detailName')).toHaveText('Chưa chọn vùng nào')
  await expect(page.locator('#hideField')).toBeDisabled()
  await expect(page.locator('#keepField')).toBeDisabled()

  // Jump across pages by clicking a Page 1 entity while viewing Page 3
  await page.locator('[data-group="ALL"]').click()
  await page.locator('#nextPageBtn').click()
  await page.locator('#nextPageBtn').click()
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 3 / 3')
  await page.locator('[data-entity-row="ent-06"]').click()
  await expect(page.locator('#pageIndicator')).toHaveText('Trang 1 / 3')
  await expect(page.locator('#detailName')).toHaveText('Địa chỉ')
})

test('bulk group actions keep ALL safe, preserve current page view with confirmation, and retain rejected items', async ({ page }) => {
  await page.goto('/#studio')

  // No manual checkbox; Page 1 is automatically marked viewed
  await expect(page.locator('#pageReviewedCheckbox')).toHaveCount(0)
  await expect(page.locator('#reviewedPagesCount')).toHaveText('1 / 3 trang đã xem')

  // Giữ nguyên cả nhóm is disabled when filter is ALL
  await expect(page.locator('#bulkKeepGroupBtn')).toBeDisabled()

  // Switch to ID_NUMBER and click Giữ nguyên cả nhóm -> prompts confirmation & keeps Page 1 viewed
  await page.locator('[data-group="ID_NUMBER"]').click()
  await expect(page.locator('#bulkKeepGroupBtn')).toBeEnabled()
  await page.locator('#bulkKeepGroupBtn').click()
  await expect(page.locator('#bulkConfirmBar')).toBeVisible()
  await page.locator('#confirmBulkKeepBtn').click()

  // All 3 ID_NUMBER detections remain visible in list as Giữ nguyên (never deleted) and Page 1 stays viewed
  await expect(page.locator('#entityList [data-entity-row]')).toHaveCount(3)
  await expect(page.locator('#cntRejected')).toHaveText('3')
  await expect(page.locator('#reviewedPagesCount')).toHaveText('1 / 3 trang đã xem')

  // Bulk hide group accepts all matching regions
  await page.locator('#bulkHideGroupBtn').click()
  await expect(page.locator('#cntRejected')).toHaveText('0')
})

test('Lock Gate blocks on pending > 0, unvisited 0-PII page, and FAILED page until retried and viewed', async ({ page }) => {
  await page.goto('/#studio')
  const lockBtn = page.locator('#lockRevisionBtn')
  await expect(page.locator('#pageReviewedCheckbox')).toHaveCount(0)
  await expect(page.locator('#reviewedPagesCount')).toHaveText('1 / 3 trang đã xem')
  await expect(lockBtn).toBeDisabled()
  await expect(page.locator('#lockGateReason')).toContainText('Chờ duyệt')

  // Resolve all pending on Page 1 -> still blocked until all 3 pages (including 0-PII Page 3) are visited
  await page.locator('#acceptAllBtn').click()
  await expect(page.locator('#cntPending')).toHaveText('0')
  await expect(lockBtn).toBeDisabled()
  await expect(page.locator('#lockGateReason')).toContainText('mở xem')

  await page.locator('#nextPageBtn').click()
  await expect(page.locator('#reviewedPagesCount')).toHaveText('2 / 3 trang đã xem')
  await expect(lockBtn).toBeDisabled()

  // Page 3 (0 PII) automatically opens Lock Gate once visited
  await page.locator('#nextPageBtn').click()
  await expect(page.locator('#reviewedPagesCount')).toHaveText('3 / 3 trang đã xem')
  await expect(lockBtn).toBeEnabled()

  // FAILED sample blocks lock and stays unviewed until retried
  await page.locator('#sampleDocSelect').selectOption('failed-page-vn')
  await expect(page.locator('#pageErrorBanner')).toBeVisible()
  await expect(page.locator('#reviewedPagesCount')).toHaveText('0 / 1 trang đã xem')
  await expect(lockBtn).toBeDisabled()

  await page.locator('#retryFailedPageBtn').click()
  await expect(page.locator('#pageErrorBanner')).toHaveCount(0)
  await expect(page.locator('#reviewedPagesCount')).toHaveText('1 / 1 trang đã xem')
  await expect(lockBtn).toBeEnabled()
})

test('DLP blocks unlocked and cross-doc exports, bulk cancel preserves state, and zero console/page errors', async ({ page }) => {
  const consoleErrors = []
  const pageErrors = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (err) => {
    pageErrors.push(err.message)
  })

  // Unlocked state blocks DLP export
  await page.goto('/#dlp')
  await expect(page.locator('#dlpNoRevisionBanner')).toBeVisible()
  await expect(page.locator('#downloadManifestBtn')).toBeDisabled()

  // Lock sample-multipage-vn in Studio
  await page.locator('[data-nav="studio"]').click()
  await expect(page.locator('#view-studio')).toBeVisible()
  await approveAndLockSampleDoc(page)
  await expect(page.locator('#view-dlp')).toBeVisible()
  await expect(page.locator('#downloadManifestBtn')).toBeEnabled()

  // Switch active Studio doc to rotated-90-vn -> DLP blocks cross-doc export
  await page.locator('[data-nav="studio"]').click()
  await page.locator('#sampleDocSelect').selectOption('rotated-90-vn')
  await expect(page.locator('#pageIndicator')).toContainText('1 / 1')
  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#dlpNoRevisionBanner')).toBeVisible()
  await expect(page.locator('#downloadManifestBtn')).toBeDisabled()

  // Switch back to sample-multipage-vn -> bulk cancel preserves state & viewed pages
  await page.locator('[data-nav="studio"]').click()
  await page.locator('#sampleDocSelect').selectOption('sample-multipage-vn')
  await expect(page.locator('#reviewedPagesCount')).toHaveText('3 / 3 trang đã xem')
  await page.locator('[data-group="ID_NUMBER"]').click()
  await page.locator('#bulkKeepGroupBtn').click()
  await expect(page.locator('#bulkConfirmBar')).toBeVisible()
  await page.locator('#cancelBulkKeepBtn').click()
  await expect(page.locator('#bulkConfirmBar')).toBeHidden()
  await expect(page.locator('#cntRejected')).toHaveText('0')
  await expect(page.locator('#reviewedPagesCount')).toHaveText('3 / 3 trang đã xem')

  expect(consoleErrors).toEqual([])
  expect(pageErrors).toEqual([])
})

test('cross-phase integration: manual geometry draw supersedes lock and rotated/mixed samples export clean DLP manifests', async ({ page }) => {
  const consoleErrors = []
  const pageErrors = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (err) => {
    pageErrors.push(err.message)
  })

  // Phase 2: approve and lock 3-page sample
  await page.goto('/#studio')
  await approveAndLockSampleDoc(page)
  await expect(page.locator('#view-dlp')).toBeVisible()
  await expect(page.locator('#downloadManifestBtn')).toBeEnabled()

  // Phase 1 geometry draw on Page 1 supersedes Phase 2 lock (returning to Studio mounts at Page 1)
  await page.locator('[data-nav="studio"]').click()
  await expect(page.locator('#view-studio')).toBeVisible()
  await expect(page.locator('#pageIndicator')).toContainText('1 / 3')

  const acceptedBefore = Number(await page.locator('#cntAccepted').innerText())
  await page.locator('#drawModeBtn').click()
  const svg = page.locator('#studioSvg')
  await svg.scrollIntoViewIfNeeded()
  const canvasBox = await svg.boundingBox()
  expect(canvasBox).not.toBeNull()
  await page.mouse.move(canvasBox.x + canvasBox.width * 0.25, canvasBox.y + canvasBox.height * 0.65)
  await page.mouse.down()
  await page.mouse.move(canvasBox.x + canvasBox.width * 0.55, canvasBox.y + canvasBox.height * 0.72, { steps: 6 })
  await page.mouse.up()
  await expect(page.locator('#cntAccepted')).toHaveText(String(acceptedBefore + 1))

  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#dlpSupersededBanner')).toBeVisible()
  await expect(page.locator('#downloadManifestBtn')).toBeDisabled()

  // Re-lock and verify manual geometry + zero raw PII text/conf in exported DLP manifest
  await page.locator('[data-nav="studio"]').click()
  await expect(page.locator('#lockRevisionBtn')).toBeEnabled()
  await page.locator('#lockRevisionBtn').click()
  await expect(page.locator('#view-dlp')).toBeVisible()
  await expect(page.locator('#downloadManifestBtn')).toBeEnabled()
  const manualManifest = await readManifest(page)
  expect(manualManifest.docId).toBe('sample-multipage-vn')
  const manualEntities = manualManifest.acceptedEntities.filter(
    (e) => e.source === 'manual' && e.canonicalGroup === 'MANUAL',
  )
  expect(manualEntities.length).toBeGreaterThanOrEqual(1)
  expect(manualEntities[0].pageNumber).toBe(1)
  expect(Array.isArray(manualEntities[0].visualRects)).toBe(true)
  expect(manualEntities[0].visualRects[0]).toHaveLength(4)
  for (const entity of manualManifest.acceptedEntities) {
    expect(entity.isCalibratedProbability).toBe(false)
    expect(Object.hasOwn(entity, 'text')).toBe(false)
    expect(Object.hasOwn(entity, 'conf')).toBe(false)
  }

  // Rotated 90 deg landscape sample -> lock -> clean DLP manifest within 841.9 x 595.3
  await page.locator('[data-nav="studio"]').click()
  await page.locator('#sampleDocSelect').selectOption('rotated-90-vn')
  await expect(page.locator('#pageIndicator')).toContainText('1 / 1')
  await expect(page.locator('#reviewedPagesCount')).toHaveText('1 / 1 trang đã xem')
  await page.locator('#acceptAllBtn').click()
  await expect(page.locator('#lockRevisionBtn')).toBeEnabled()
  await page.locator('#lockRevisionBtn').click()
  await expect(page.locator('#view-dlp')).toBeVisible()
  const rotatedManifest = await readManifest(page)
  expect(rotatedManifest.docId).toBe('rotated-90-vn')
  expect(rotatedManifest.acceptedEntities.length).toBeGreaterThan(0)
  for (const entity of rotatedManifest.acceptedEntities) {
    expect(entity.isCalibratedProbability).toBe(false)
    expect(Object.hasOwn(entity, 'text')).toBe(false)
    expect(Object.hasOwn(entity, 'conf')).toBe(false)
    for (const [x0, y0, x1, y1] of entity.visualRects) {
      expect(x0).toBeGreaterThanOrEqual(0)
      expect(y0).toBeGreaterThanOrEqual(0)
      expect(x1).toBeLessThanOrEqual(841.9)
      expect(y1).toBeLessThanOrEqual(595.3)
    }
  }

  // Mixed sample with untrusted OCR warning -> accept -> auto-viewed -> lock -> clean DLP manifest
  await page.locator('[data-nav="studio"]').click()
  await page.locator('#sampleDocSelect').selectOption('mixed-stamped-vn')
  await expect(page.locator('#pageWarningBanner')).toBeVisible()
  await expect(page.locator('#reviewedPagesCount')).toHaveText('1 / 1 trang đã xem')
  await page.locator('#acceptAllBtn').click()
  await expect(page.locator('#lockRevisionBtn')).toBeEnabled()
  await page.locator('#lockRevisionBtn').click()
  await expect(page.locator('#view-dlp')).toBeVisible()
  const mixedManifest = await readManifest(page)
  expect(mixedManifest.docId).toBe('mixed-stamped-vn')
  expect(mixedManifest.acceptedEntities.length).toBeGreaterThan(0)
  for (const entity of mixedManifest.acceptedEntities) {
    expect(entity.isCalibratedProbability).toBe(false)
    expect(Object.hasOwn(entity, 'text')).toBe(false)
    expect(Object.hasOwn(entity, 'conf')).toBe(false)
  }

  expect(consoleErrors).toEqual([])
  expect(pageErrors).toEqual([])
})

test('Studio keyboard shortcuts, Ctrl+Z/Y undo/redo, focus/dialog/lock guards, and ? help dialog', async ({ page }) => {
  const consoleErrors = []
  const pageErrors = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (err) => {
    pageErrors.push(err.message)
  })

  await page.goto('/#studio')
  await expect(page.locator('#pageIndicator')).toContainText('1 / 3')

  // Responsive <kbd> badge visibility: visible on desktop, hidden on mobile
  const firstKbd = page.locator('#hideField .studio-kbd')
  const vpWidth = page.viewportSize()?.width ?? 1440
  if (vpWidth >= 1024) {
    await expect(firstKbd).toBeVisible()
  } else {
    await expect(firstKbd).toBeHidden()
  }

  // Blur before sending single-key shortcuts; KeyA accepts & advances to next pending
  const totalRows = await page.locator('#entityList [data-entity-row]').count()
  const acceptedBefore = Number(await page.locator('#cntAccepted').innerText())
  await page.keyboard.press('KeyA')
  await expect(page.locator('#cntAccepted')).toHaveText(String(acceptedBefore + 1))

  // KeyX keeps/rejects AI region & advances; Delete must NOT delete AI region
  await page.keyboard.press('KeyX')
  await expect(page.locator('#cntRejected')).toHaveText('1')
  await page.keyboard.press('Delete')
  await expect(page.locator('#entityList [data-entity-row]')).toHaveCount(totalRows)

  // Ctrl+Z undoes rejection, Ctrl+Y redoes rejection
  await page.keyboard.press('Control+KeyZ')
  await expect(page.locator('#cntRejected')).toHaveText('0')
  await page.keyboard.press('Control+KeyY')
  await expect(page.locator('#cntRejected')).toHaveText('1')

  // ArrowDown moves selection cleanly
  const selectedBeforeArrow = await page
    .locator('#entityList [data-entity-row][aria-pressed="true"]')
    .getAttribute('data-entity-row')
  await page.keyboard.press('ArrowDown')
  const selectedAfterArrow = await page
    .locator('#entityList [data-entity-row][aria-pressed="true"]')
    .getAttribute('data-entity-row')
  expect(selectedAfterArrow).not.toBe(selectedBeforeArrow)

  // KeyD toggles draw mode, Escape cancels draw mode; draw + Delete + Ctrl+Z/Y works for manual box
  await page.keyboard.press('KeyD')
  await expect(page.locator('#drawModeBtn')).toHaveAttribute('aria-pressed', 'true')
  await page.keyboard.press('Escape')
  await expect(page.locator('#drawModeBtn')).toHaveAttribute('aria-pressed', 'false')

  await page.keyboard.press('KeyD')
  const svg = page.locator('#studioSvg')
  await svg.scrollIntoViewIfNeeded()
  const box = await svg.boundingBox()
  await page.mouse.move(box.x + box.width * 0.2, box.y + box.height * 0.55)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * 0.45, box.y + box.height * 0.62, { steps: 5 })
  await page.mouse.up()
  await expect(page.locator('#entityList [data-entity-row]')).toHaveCount(totalRows + 1)

  await page.keyboard.press('Delete')
  await expect(page.locator('#entityList [data-entity-row]')).toHaveCount(totalRows)
  await page.keyboard.press('Control+KeyZ')
  await expect(page.locator('#entityList [data-entity-row]')).toHaveCount(totalRows + 1)
  await page.keyboard.press('Control+KeyY')
  await expect(page.locator('#entityList [data-entity-row]')).toHaveCount(totalRows)

  // Navigation ([ / ]), Zoom (+ / 0), Rotate (R)
  await page.keyboard.press('BracketRight')
  await expect(page.locator('#pageIndicator')).toContainText('2 / 3')
  await page.keyboard.press('BracketLeft')
  await expect(page.locator('#pageIndicator')).toContainText('1 / 3')
  await page.keyboard.press('Equal')
  await expect(page.locator('#zoomLevel')).toHaveText('125%')
  await page.keyboard.press('Digit0')
  await expect(page.locator('#zoomLevel')).toHaveText('100%')
  await page.keyboard.press('KeyR')
  await expect(page.locator('#rotateViewBtn')).toContainText('Xoay 90°')

  // Focus guard on <select> and open <dialog> (#cmdDialog)
  await page.locator('#sampleDocSelect').focus()
  await page.keyboard.press('KeyR')
  await expect(page.locator('#rotateViewBtn')).toContainText('Xoay 90°')
  await page.locator('#sampleDocSelect').evaluate((el) => el.blur())

  await page.keyboard.press('Control+KeyK')
  await expect(page.locator('#cmdDialog')).toBeVisible()
  await page.keyboard.press('KeyR')
  await expect(page.locator('#rotateViewBtn')).toContainText('Xoay 90°')
  await page.keyboard.press('Escape')
  await expect(page.locator('#cmdDialog')).toBeHidden()

  // ? opens shortcut help dialog, Escape or close button dismisses it
  await page.keyboard.press('?')
  await expect(page.locator('#shortcutHelpDialog')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('#shortcutHelpDialog')).toBeHidden()
  await page.locator('#shortcutHelpBtn').click()
  await expect(page.locator('#shortcutHelpDialog')).toBeVisible()
  await page.locator('#closeShortcutHelpBtn').click()
  await expect(page.locator('#shortcutHelpDialog')).toBeHidden()

  // Lock clears undo stack & Ctrl+Z is blocked once LOCKED
  await approveAndLockSampleDoc(page)
  await expect(page.locator('#view-dlp')).toBeVisible()
  await expect(page.locator('#downloadManifestBtn')).toBeEnabled()
  await page.locator('[data-nav="studio"]').click()
  await page.keyboard.press('Control+KeyZ')
  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#dlpSupersededBanner')).toHaveCount(0)
  await expect(page.locator('#downloadManifestBtn')).toBeEnabled()

  expect(consoleErrors).toEqual([])
  expect(pageErrors).toEqual([])
})

test('review fixes: no-op clicks keep LOCKED, toolbar Undo/Redo buttons work, and unlocked DLP banner is neutral', async ({ page }) => {
  const consoleErrors = []
  const pageErrors = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (err) => {
    pageErrors.push(err.message)
  })

  // Unlocked DLP shows neutral unverified banner (no fake phone leak verdict)
  await page.goto('/#dlp')
  await expect(page.locator('#dlpNoRevisionBanner')).toBeVisible()
  await expect(page.locator('#dlpVerdictBanner')).toContainText('Chưa có kết quả kiểm định DLP hiệu lực')
  await expect(page.locator('#dlpVerdictBanner')).not.toContainText('Phát hiện rò rỉ SĐT')

  // Toolbar #undoBtn and #redoBtn start disabled, activate on mutation, and clear on LOCKED
  await page.locator('[data-nav="studio"]').click()
  const undoBtn = page.locator('#undoBtn')
  const redoBtn = page.locator('#redoBtn')
  await expect(undoBtn).toBeDisabled()
  await expect(redoBtn).toBeDisabled()

  const acceptedBefore = Number(await page.locator('#cntAccepted').innerText())
  await page.locator('#hideField').click()
  await expect(page.locator('#cntAccepted')).toHaveText(String(acceptedBefore + 1))
  await expect(undoBtn).toBeEnabled()
  await expect(redoBtn).toBeDisabled()

  await undoBtn.click()
  await expect(page.locator('#cntAccepted')).toHaveText(String(acceptedBefore))
  await expect(redoBtn).toBeEnabled()
  await redoBtn.click()
  await expect(page.locator('#cntAccepted')).toHaveText(String(acceptedBefore + 1))

  // Draw a manual region, lock document, then verify no-op #acceptAllBtn & non-drag click stay LOCKED
  await page.locator('#drawModeBtn').click()
  const svg = page.locator('#studioSvg')
  await svg.scrollIntoViewIfNeeded()
  const box = await svg.boundingBox()
  await page.mouse.move(box.x + box.width * 0.2, box.y + box.height * 0.65)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * 0.45, box.y + box.height * 0.72, { steps: 5 })
  await page.mouse.up()
  await expect(page.locator('#entityList [data-entity-row^="manual-"]')).toHaveCount(1)

  await approveAndLockSampleDoc(page)
  await expect(page.locator('#view-dlp')).toBeVisible()
  await expect(page.locator('#downloadManifestBtn')).toBeEnabled()

  await page.locator('[data-nav="studio"]').click()
  await expect(undoBtn).toBeDisabled()
  await expect(redoBtn).toBeDisabled()

  // No-op #acceptAllBtn (all Page 1 regions already accepted) must NOT supersede LOCKED
  await page.locator('#acceptAllBtn').click()
  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#dlpSupersededBanner')).toHaveCount(0)
  await expect(page.locator('#downloadManifestBtn')).toBeEnabled()

  // Clicking an already-selected manual region without dragging must NOT supersede LOCKED
  await page.locator('[data-nav="studio"]').click()
  await page.locator('#entityList [data-entity-row^="manual-"]').click()
  const manualRect = page.locator('#studioSvg g.manual-drag-target rect').first()
  await manualRect.scrollIntoViewIfNeeded()
  const rectBox = await manualRect.boundingBox()
  await page.mouse.click(rectBox.x + rectBox.width / 2, rectBox.y + rectBox.height / 2)

  await page.locator('[data-nav="dlp"]').click()
  await expect(page.locator('#dlpSupersededBanner')).toHaveCount(0)
  await expect(page.locator('#downloadManifestBtn')).toBeEnabled()

  expect(consoleErrors).toEqual([])
  expect(pageErrors).toEqual([])
})
