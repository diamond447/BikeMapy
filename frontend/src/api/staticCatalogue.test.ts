import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  answer,
  createStaticFetch,
  decodeLine,
  distanceTo,
  fold,
  lineCrosses,
  readIndex,
} from './staticCatalogue'

const A = '00000000-0000-4000-8000-000000000001'
const B = '00000000-0000-4000-8000-000000000002'
const C = '00000000-0000-4000-8000-000000000003'
const API = 'https://api.example.test/api/v1/routes/'

const row = (
  id: string,
  title: string,
  distance: string | null,
  updated: string,
  thread: number,
  line: string,
) => [
  id,
  `route-${id.at(-1)}`,
  title,
  distance,
  null,
  null,
  'loop',
  'available',
  0,
  updated,
  updated,
  thread,
  [],
  [
    [
      `https://mapy.com/s/${id.at(-1)}`,
      '',
      'available',
      null,
      null,
      [[`https://forum.example.test/${id.at(-1)}`, thread, 0, '2023-12-31T23:30:00Z']],
    ],
  ],
  line,
  'abc',
]

// Encoded by PostGIS' algorithm at three digits: (15, 50) to (15.1, 50.05).
const NORTH = '_t`B_ry\\cBgE'
const index = {
  format: 1,
  threads: [
    [7, 'Šumava na kole', 'https://forum.example.test/7'],
    [8, 'Brno', 'https://forum.example.test/8'],
  ],
  people: ['Jarda'],
  routes: [
    row(A, 'První', '9000.00', '2026-03-03T00:00:00Z', 0, NORTH),
    row(B, 'Druhá', '30000.50', '2026-02-02T00:00:00Z', 0, NORTH),
    row(C, 'Třetí', null, '2026-01-01T00:00:00Z', 1, ''),
  ],
}
const entries = () => readIndex(structuredClone(index) as never)
type Page = { count: number; next: string | null; results: { id: string }[] }
const list = (query: string) => answer(entries(), new URL(`${API}?${query}`)) as Page
const ids = (query: string) => list(query).results.map(({ id }) => id)

describe('static catalogue', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('reads lines and folds diacritics', () => {
    const line = decodeLine(NORTH)
    expect(line).toHaveLength(2)
    expect(fold('Šumava ŘEKA')).toBe(' sumava reka')
  })

  it('knows when a line crosses a box without a point inside it', () => {
    const line: [number, number][] = [
      [0, 0],
      [10, 10],
    ]
    expect(lineCrosses(line, [4, 4, 5, 5])).toBe(true)
    expect(lineCrosses(line, [6, 1, 9, 3])).toBe(false)
    expect(distanceTo(line, [5, 5])).toBeCloseTo(0)
    expect(distanceTo(line, [0, 10])).toBeCloseTo(Math.hypot(5, 5))
  })

  it('filters by range, thread, author and the Prague year', () => {
    expect(ids('min_distance_m=9000&max_distance_m=30000')).toEqual([A])
    expect(ids('thread=8')).toEqual([C])
    expect(ids('author=jarda')).toEqual([A, B, C])
    // 23:30 UTC on New Year's Eve is already 2024 in Prague.
    expect(ids('year=2024')).toEqual([A, B, C])
    expect(ids('year=2023')).toEqual([])
  })

  it('finds text without diacritics', () => {
    expect(ids('search=sumava')).toEqual([A, B])
    expect(ids('search=sum')).toEqual([A, B])
    expect(ids('search=umava')).toEqual([])
    expect(ids('search=%C5%A0umav%20druha')).toEqual([B])
  })

  it('pages like the API', () => {
    const first = list('page_size=2')
    expect(first.count).toBe(3)
    expect(new URL(first.next!, API).searchParams.get('page')).toBe('2')
    expect(ids('page_size=2&page=2')).toEqual([C])
    expect(list('page_size=2&page=2').next).toBeNull()
  })

  it('groups by thread, the latest first', () => {
    const page = answer(entries(), new URL(`${API}threads/`)) as {
      route_count: number
      results: { thread: { id: number }; route_count: number; route: { id: string } | null }[]
    }
    expect(page.route_count).toBe(3)
    expect(page.results.map(({ thread, route_count }) => [thread.id, route_count])).toEqual([
      [7, 2],
      [8, 1],
    ])
    expect(page.results[0].route).toBeNull()
    expect(page.results[1].route?.id).toBe(C)
  })

  it('answers the client from the files, and retries after a failure', async () => {
    const files: Record<string, unknown> = {
      'current.json': { index: 'index/1.json' },
      'index/1.json': index,
      [`r/${A}.abc.json`]: {
        route: { id: A, slug: 'route-1', title: 'První', gpx_download_url: 'gpx/1/route-1.gpx' },
        geometry: { type: 'LineString', coordinates: [[15, 50]] },
      },
    }
    let down = true
    const network = vi.fn(async (url: string) =>
      down
        ? new Response('', { status: 503 })
        : Response.json(files[url.replace('https://files.example.test/', '')]),
    )
    vi.stubGlobal('fetch', network)
    const ask = createStaticFetch('https://files.example.test/')
    await expect(ask(new Request(API))).rejects.toThrow('503')
    down = false

    const detail = await (await ask(new Request(`${API}${A}/`))).json()
    expect(detail.gpx_download_url).toBe('https://files.example.test/gpx/1/route-1.gpx')
    const geometry = await (await ask(new Request(`${API}${A}/geometry/`))).json()
    expect(geometry.geometry.type).toBe('LineString')
    // The failed pointer, then pointer, index and one route file; the rest is memory.
    expect(network).toHaveBeenCalledTimes(4)
    expect((await ask(new Request(`${API}${B.replace('2', '9')}/`))).status).toBe(404)
    expect((await ask(new Request(`${API}?year=nope`))).status).toBe(400)
  })

  it('opens a route that was published again since the page loaded', async () => {
    const newer = structuredClone(index)
    const row = newer.routes.find(([id]) => id === A) as unknown[]
    row[row.length - 1] = 'def'
    const file = (title: string) => ({
      route: { id: A, slug: 'route-1', title, gpx_download_url: null },
      geometry: { type: 'LineString', coordinates: [[15, 50]] },
    })
    let files: Record<string, unknown> = {
      'current.json': { index: 'index/1.json' },
      'index/1.json': index,
    }
    const network = vi.fn(async (url: string) => {
      const found = files[url.replace('https://files.example.test/', '')]
      return found ? Response.json(found) : new Response('', { status: 404 })
    })
    vi.stubGlobal('fetch', network)
    const ask = createStaticFetch('https://files.example.test/')
    await ask(new Request(API))
    files = {
      'current.json': { index: 'index/2.json' },
      'index/2.json': newer,
      [`r/${A}.def.json`]: file('Opravená'),
    }

    const [detail, geometry] = await Promise.all([
      ask(new Request(`${API}${A}/`)),
      ask(new Request(`${API}${A}/geometry/`)),
    ])
    expect((await detail.json()).title).toBe('Opravená')
    expect(geometry.status).toBe(200)
    // Two pointers and indexes, the file that is gone and the new one.
    expect(network).toHaveBeenCalledTimes(6)
  })

  it('opens a route that was added since the page loaded', async () => {
    const file = {
      route: { id: A, slug: 'route-1', title: 'Nová', gpx_download_url: null },
      geometry: { type: 'LineString', coordinates: [[15, 50]] },
    }
    let files: Record<string, unknown> = {
      'current.json': { index: 'index/1.json' },
      'index/1.json': { ...index, routes: index.routes.filter(([id]) => id !== A) },
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        const found = files[url.replace('https://files.example.test/', '')]
        return found ? Response.json(found) : new Response('', { status: 404 })
      }),
    )
    const ask = createStaticFetch('https://files.example.test/')
    expect((await ask(new Request(`${API}${A}/`))).status).toBe(404)
    files = {
      'current.json': { index: 'index/2.json' },
      'index/2.json': index,
      [`r/${A}.${index.routes.find(([id]) => id === A)!.at(-1) as string}.json`]: file,
    }
    const detail = await ask(new Request(`${API}${A}/`))
    expect((await detail.json()).title).toBe('Nová')
  })
})
