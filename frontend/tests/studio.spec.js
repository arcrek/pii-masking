import { expect, test } from '@playwright/test'
import { readFile } from 'node:fs/promises'

async function readManifest(page) {
  const downloadEvent = page.waitForEvent('download')
  await page.locator('#downloadManifestBtn').click()
  const download = await downloadEvent
  return JSON.parse(await readFile(await download.path(), 'utf8'))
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
  await page.locator('#lockRevisionBtn').click()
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

test('editing Studio after locking preserves the export until the next lock', async ({ page }) => {
  await page.goto('/#studio')
  await page.locator('#lockRevisionBtn').click()
  const locked = await readManifest(page)
  await page.locator('[data-nav="studio"]').click()
  await page.locator('#hideField').click()
  await page.locator('[data-nav="dlp"]').click()
  const unchanged = await readManifest(page)
  expect(unchanged.revision).toBe(locked.revision)
  expect(unchanged.acceptedEntities).toEqual(locked.acceptedEntities)

  await page.locator('[data-nav="studio"]').click()
  await page.locator('#lockRevisionBtn').click()
  const updated = await readManifest(page)
  expect(updated.revision).not.toBe(locked.revision)
  expect(updated.acceptedEntities).toHaveLength(locked.acceptedEntities.length + 1)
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
