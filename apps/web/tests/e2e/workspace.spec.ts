import { expect, test } from '@playwright/test'

test('workspace connects to the local API without rendering errors', async ({ page }, testInfo) => {
  const browserErrors: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'error') browserErrors.push(message.text())
  })
  page.on('pageerror', (error) => browserErrors.push(error.message))

  await page.goto('/')

  await expect(page.getByRole('heading', { name: '研究项目', exact: true })).toBeVisible()
  await expect(page.getByText('暂无研究项目')).toBeVisible()
  await expect(page.getByText('本地服务正常').first()).toBeVisible()
  await expect(page.getByText('0.1.0')).toBeVisible()
  await expect
    .poll(() =>
      page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    )
    .toBe(true)
  expect(browserErrors).toEqual([])

  await page.screenshot({ path: testInfo.outputPath('workspace.png'), fullPage: true })
})

test('mobile navigation opens with reachable controls', async ({ page, isMobile }, testInfo) => {
  test.skip(!isMobile, 'Mobile-only interaction')
  await page.goto('/')

  await page.getByRole('button', { name: '打开导航' }).click()
  await expect(page.getByRole('navigation', { name: '主要导航' })).toBeVisible()
  const closeButton = page.getByRole('button', { name: '关闭导航' }).last()
  await expect(closeButton).toBeVisible()

  const bounds = await closeButton.boundingBox()
  expect(bounds).not.toBeNull()
  expect(bounds?.x).toBeGreaterThanOrEqual(0)
  expect((bounds?.x ?? 0) + (bounds?.width ?? 0)).toBeLessThanOrEqual(
    page.viewportSize()?.width ?? 0,
  )

  await page.screenshot({ path: testInfo.outputPath('navigation-open.png'), fullPage: true })
})
