import { test, expect, type Page } from '@playwright/test'
import { mockMapTiles } from './mapTiles'

const base = {
  categories: [],
  ascent_m: null,
  descent_m: null,
  loop_status: 'unknown',
  source_status: 'unknown',
  sources: [],
  variants: [],
  geometry: null,
  reviewed: false,
  elevation_profile: [],
  gpx_download_url: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}
const route = (n: number, title: string, km: number) => ({
  ...base,
  id: `${n}1111111-1111-4111-8111-111111111111`,
  slug: title.toLowerCase().replace(/ /g, '-'),
  title,
  distance_m: km * 1000,
})
const brno = [route(1, 'Brno north loop', 18), route(2, 'Brno dam ride', 42)]
const lone = route(3, 'Jeseniky ridge', 64)

const json = (body: unknown) => ({
  status: 200,
  contentType: 'application/json',
  body: JSON.stringify(body),
})

async function installFixtures(page: Page) {
  const threadQueries: string[] = []
  await mockMapTiles(page)
  await page.route('**/api/v1/routes/**', (request) => {
    const url = new URL(request.request().url())
    const { pathname } = url
    if (pathname.endsWith('/viewport/'))
      return request.fulfill(
        json({ mode: 'heatmap', zoom: 7, cells: [], routes: [], truncated: false }),
      )
    if (pathname.endsWith('/threads/'))
      return request.fulfill(
        json({
          count: 2,
          next: null,
          previous: null,
          route_count: 3,
          results: [
            {
              thread: { id: 7, title: 'Brněnsko a okolí', url: 'https://forum.test/7' },
              route_count: 2,
              min_distance_m: 18000,
              max_distance_m: 42000,
              bounds: [16.5, 49.1, 16.8, 49.3],
              route: null,
            },
            {
              thread: { id: 9, title: 'Jeseníky', url: 'https://forum.test/9' },
              route_count: 1,
              min_distance_m: 64000,
              max_distance_m: 64000,
              bounds: null,
              route: lone,
            },
          ],
        }),
      )
    const thread = url.searchParams.get('thread')
    if (thread) threadQueries.push(thread)
    const results = thread === '7' ? brno : [...brno, lone]
    return request.fulfill(json({ count: results.length, next: null, previous: null, results }))
  })
  return threadQueries
}

test('groups the list by forum thread and opens one thread', async ({ page }) => {
  const threadQueries = await installFixtures(page)
  await page.goto('/?inview=0')

  const list = page.locator('.route-list')
  await expect(page.getByRole('button', { name: /jeseniky ridge/i })).toBeVisible()
  const thread = page.getByRole('button', { name: /brněnsko a okolí: show 2 routes/i })
  await expect(thread).toContainText('18.0–42.0 km')
  await expect(list.getByText('Brno north loop')).toHaveCount(0)

  await thread.click()
  await expect(page.getByRole('heading', { name: 'Brněnsko a okolí' })).toBeVisible()
  await expect(page.getByRole('button', { name: /brno north loop/i })).toBeVisible()
  await expect(page.getByRole('button', { name: /brno dam ride/i })).toBeVisible()
  await expect(page.getByRole('button', { name: /jeseniky ridge/i })).toHaveCount(0)
  expect(threadQueries).toContain('7')

  await page.getByRole('button', { name: /all threads/i }).click()
  await expect(page.getByRole('button', { name: /jeseniky ridge/i })).toBeVisible()
  await expect(page.getByRole('button', { name: /brno north loop/i })).toHaveCount(0)
})
