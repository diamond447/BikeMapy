import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { MockMap } = vi.hoisted(() => {
  class MockMap {
    static last: MockMap | undefined
    /** The base map's tiles never load, so the map never goes idle. */
    static baseTilesHang = false
    sources: Record<string, { setData: ReturnType<typeof vi.fn> }> = {}
    layers = new Set<string>()
    handlers: Record<string, (event?: never) => void> = {}
    loadListeners = 0
    /** Layers a filter was set on while they were not on the map: MapLibre reports an error. */
    missingLayers: string[] = []
    features: Array<{ id?: number; source?: string; properties: { routeId?: string } }> = []
    layerOrder: Array<{ id: string; before?: string }> = []
    filters: Record<string, unknown> = {}
    layout: Record<string, Record<string, unknown>> = {}
    constructor() {
      MockMap.last = this
    }
    on(event: string, handler: (event?: never) => void) {
      this.handlers[event] = handler
      // Later style.load listeners fire a little later, as on a busy machine: nothing may depend
      // on two of them running in the same tick.
      if (event === 'style.load') setTimeout(handler, this.loadListeners++ === 0 ? 0 : 30)
      if (event === 'render') setTimeout(handler, 0)
      return this
    }
    once(event: string, handler: (event?: never) => void) {
      this.on(event, handler)
      if (event === 'idle' && !MockMap.baseTilesHang) setTimeout(handler, 0)
      return this
    }
    addControl() {
      return this
    }
    addSource(id: string) {
      this.sources[id] = { setData: vi.fn() }
      return this
    }
    getSource(id: string) {
      return this.sources[id]
    }
    addLayer(layer: { id: string }, before?: string) {
      this.layers.add(layer.id)
      this.layerOrder.push({ id: layer.id, before })
      return this
    }
    removeLayer(id: string) {
      delete this.filters[id]
      this.layers.delete(id)
    }
    isSourceLoaded(id: string) {
      return Boolean(this.sources[id])
    }
    removeSource(id: string) {
      delete this.sources[id]
    }
    off() {
      return this
    }
    setFilter(id: string, filter: unknown) {
      if (!this.layers.has(id)) {
        this.missingLayers.push(id)
        return
      }
      this.filters[id] = filter
    }
    getLayer(id: string) {
      return this.layers.has(id) ? { id } : undefined
    }
    setLayoutProperty(id: string, name: string, value: unknown) {
      this.layout[id] = { ...this.layout[id], [name]: value }
      return this
    }
    queryRenderedFeatures() {
      return this.features
    }
    getCenter() {
      return { lng: 16.6, lat: 49.2 }
    }
    getBounds() {
      return { getWest: () => 16, getSouth: () => 49, getEast: () => 17, getNorth: () => 50 }
    }
    getZoom() {
      return 7.5
    }
    canvas = { style: { cursor: '' } }
    getCanvas() {
      return this.canvas
    }
    jumpTo = vi.fn()
    fitBounds = vi.fn()
    remove() {
      return this
    }
  }
  return { MockMap }
})
const failLocation = vi.hoisted(() => ({ current: () => {} }))
vi.mock('maplibre-gl', () => ({
  Map: MockMap,
  AttributionControl: class {},
  NavigationControl: class {},
  GeolocateControl: class {
    on(_event: string, listener: () => void) {
      failLocation.current = listener
    }
  },
  setWorkerUrl: vi.fn(),
  addProtocol: vi.fn(),
}))
vi.mock('pmtiles', () => ({
  Protocol: class {
    tile = vi.fn()
  },
}))

// The thread groups come from whatever each test serves for the route list: a plain
// list becomes one group per route, a paged or inconsistent one a thread to open first.
vi.mock('./discovery/threadsApi', async () => {
  const { apiClient: client } = await import('./api/client')
  return {
    fetchThreadGroups: vi.fn(async (query: Record<string, string>, signal: AbortSignal) => {
      const listQuery = { ...query }
      delete listQuery.near
      const { data, error } = await client.GET('/api/v1/routes/', {
        params: { query: listQuery } as never,
        signal,
      })
      if (error || !data || !Array.isArray((data as { results?: unknown }).results))
        return { data: undefined, error: error ?? { detail: 'unavailable' } }
      const list = data as { count: number; next: string | null; results: Array<{ id: string }> }
      const thread = (id: number) => ({ id, title: `Thread ${id}`, url: `https://f.test/${id}` })
      // A list that pages, or whose count disagrees with its rows, is one thread to open.
      const groups =
        list.next || list.count !== list.results.length
          ? [
              {
                thread: thread(1),
                route_count: list.count,
                min_distance_m: null,
                max_distance_m: null,
                bounds: null,
                route: null,
              },
            ]
          : list.results.map((item, index) => ({
              thread: thread(index + 1),
              route_count: 1,
              min_distance_m: null,
              max_distance_m: null,
              bounds: null,
              route: item,
            }))
      return {
        data: {
          count: groups.length,
          next: null,
          previous: null,
          route_count: list.count,
          results: groups,
        },
        error: undefined,
      }
    }),
  }
})

import type { components } from './api/generated/schema'
import { apiClient } from './api/client'
import { fetchThreadGroups } from './discovery/threadsApi'
import { STORAGE_KEY, categoriesEnabled, writeUrl } from './discovery/state'
import App from './App'

const route: components['schemas']['Route'] = {
  id: '11111111-1111-4111-8111-111111111111',
  slug: 'south-ridge',
  title: 'South ridge loop',
  categories: [{ slug: 'gravel', name: 'Gravel' }],
  distance_m: '42000.00',
  ascent_m: '630.00',
  descent_m: '620.00',
  loop_status: 'loop',
  source_status: 'verified',
  sources: [
    {
      mapy_url: 'https://mapy.com/s/south-ridge',
      title: 'South ridge on Mapy.com',
      status: 'verified',
      last_checked_at: '2026-02-01T00:00:00Z',
      last_successful_check_at: '2026-02-02T00:00:00Z',
      posts: [
        {
          url: 'https://bikeforum.example/thread/route#post-1',
          thread_title: 'South ridge source discussion',
          thread_url: 'https://bikeforum.example/thread/route',
          author: null,
          posted_at: '2026-01-15T00:00:00Z',
        },
      ],
    },
  ],
  variants: [],
  geometry: null,
  reviewed: false,
  elevation_profile: [
    { distance_m: 0, elevation_m: 220 },
    { distance_m: 42000, elevation_m: 360 },
  ],
  gpx_download_url: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}
const geometry: components['schemas']['SpatialRoute']['geometry'] = {
  type: 'LineString',
  coordinates: [
    [16, 49],
    [16.2, 49.4],
    [16.8, 49.1],
  ],
}
const secondRoute = {
  ...route,
  id: '22222222-2222-4222-8222-222222222222',
  slug: 'north-ridge',
  title: 'North ridge loop',
}
const remoteRoute = {
  ...route,
  id: '33333333-3333-4333-8333-333333333333',
  slug: 'remote-route',
  title: 'Remote route outside page',
}
const thirdRoute = {
  ...route,
  id: '44444444-4444-4444-8444-444444444444',
  slug: 'third-ridge',
  title: 'Third ridge loop',
}

function mockApi(success = false) {
  return vi.spyOn(apiClient, 'GET').mockImplementation(((path: string) => {
    if (!success) return Promise.resolve({ data: undefined, error: { detail: 'offline' } }) as never
    if (path.includes('/geometry/')) {
      const selected = path.includes(secondRoute.id)
        ? secondRoute
        : path.includes(remoteRoute.id)
          ? remoteRoute
          : route
      return Promise.resolve({
        data: { id: selected.id, slug: selected.slug, title: selected.title, geometry },
        error: undefined,
      }) as never
    }
    if (path.includes('/{route_id}/')) {
      return Promise.resolve({ data: remoteRoute, error: undefined }) as never
    }
    if (path.includes('/viewport/'))
      return Promise.resolve({
        data: { mode: 'heatmap', zoom: 7, data_zoom: 7, cells: [], routes: [], truncated: false },
        error: undefined,
      }) as never
    return Promise.resolve({
      data: { count: 2, next: null, previous: null, results: [route, secondRoute] },
      error: undefined,
    }) as never
  }) as never)
}

/** A paged list arrives as one forum thread; open it to page through its routes. */
async function openPagedThread() {
  fireEvent.click(await screen.findByRole('button', { name: /thread 1: show \d+ routes/i }))
}

function mockRoutePages(handler: (query: Record<string, string>) => unknown) {
  return vi.spyOn(apiClient, 'GET').mockImplementation(((path: string, options?: unknown) => {
    if (path === '/api/v1/routes/') {
      const query =
        (options as { params?: { query?: Record<string, string> } })?.params?.query ?? {}
      return Promise.resolve({ data: handler(query), error: undefined }) as never
    }
    if (path.includes('/geometry/'))
      return Promise.resolve({
        data: { id: route.id, slug: route.slug, title: route.title, geometry },
        error: undefined,
      }) as never
    if (path.includes('/viewport/'))
      return Promise.resolve({
        data: { mode: 'heatmap', zoom: 7, data_zoom: 7, cells: [], routes: [], truncated: false },
        error: undefined,
      }) as never
    return Promise.resolve({ data: remoteRoute, error: undefined }) as never
  }) as never)
}

describe('BikeMapy route discovery', () => {
  beforeEach(() => {
    localStorage.clear()
    window.history.replaceState({}, '', '/')
    mockApi()
  })
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('introduces the catalogue and exposes the map landmarks', () => {
    render(<App />)
    expect(
      screen.getByRole('heading', { name: /routes in view|reading the archive/i }),
    ).toBeInTheDocument()
    expect(screen.getByRole('region', { name: /route map/i })).toBeInTheDocument()
    expect(screen.getByRole('searchbox', { name: /search routes/i })).toBeInTheDocument()
  })

  it('says when the position does not come', async () => {
    render(<App />)
    await waitFor(() => expect(MockMap.last).toBeTruthy())
    act(() => failLocation.current())
    expect(screen.getByText('Your location is not available')).toBeInTheDocument()
  })

  it('exposes legal documents, independence notice, and map attribution in the footer', () => {
    render(<App />)
    expect(screen.getByRole('contentinfo', { name: /legal and attribution/i })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Terms' })).toHaveAttribute(
      'href',
      'https://github.com/diamond447/BikeMapy/blob/main/docs/terms.md',
    )
    expect(screen.getByRole('link', { name: 'Privacy' })).toHaveAttribute(
      'href',
      'https://github.com/diamond447/BikeMapy/blob/main/docs/privacy.md',
    )
    expect(screen.getByRole('link', { name: 'Removal Policy' })).toHaveAttribute(
      'href',
      'https://github.com/diamond447/BikeMapy/blob/main/docs/removal-policy.md',
    )
    expect(screen.getByRole('link', { name: 'Source code (AGPL-3.0)' })).toHaveAttribute(
      'href',
      'https://github.com/diamond447/BikeMapy',
    )
    expect(
      screen.getByText(/independent project; no affiliation with mapy\.com/i),
    ).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'OpenFreeMap' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'OpenStreetMap contributors' })).toHaveAttribute(
      'href',
      'https://www.openstreetmap.org/copyright',
    )
    expect(screen.getByRole('link', { name: 'Waymarked Trails' })).toHaveAttribute(
      'href',
      'https://cycling.waymarkedtrails.org/',
    )
  })

  it('renders a route, selects it, and requests the full geometry', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    const card = await screen.findByRole('button', { name: /south ridge loop/i })
    await user.click(card)
    expect(await screen.findByRole('heading', { name: /south ridge loop/i })).toBeInTheDocument()
    expect(window.location.search).toContain(`route=${route.id}`)
    expect(apiClient.GET).toHaveBeenCalledWith('/api/v1/routes/{route_id}/geometry/', {
      params: { path: { route_id: route.id } },
    })
  })

  it('moves focus into keyboard-opened detail and restores the originating card', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    const card = await screen.findByRole('button', { name: /south ridge loop/i })
    card.focus()
    await user.keyboard('{Enter}')

    const heading = await screen.findByRole('heading', { name: /south ridge loop/i })
    expect(heading).toHaveFocus()

    const back = screen.getByRole('button', { name: /back to results/i })
    back.focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(card).toHaveFocus())
  })

  it('restores the originating card when browser Back returns to results', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    const card = await screen.findByRole('button', { name: /south ridge loop/i })
    card.focus()
    await user.keyboard('{Enter}')
    await screen.findByRole('heading', { name: /south ridge loop/i })

    window.history.back()
    await waitFor(() => expect(card).toHaveFocus())
  })

  it('does not move focus into detail for pointer selection', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    const card = await screen.findByRole('button', { name: /south ridge loop/i })
    await user.click(card)
    await screen.findByRole('heading', { name: /south ridge loop/i })
    expect(screen.getByRole('heading', { name: /south ridge loop/i })).not.toHaveFocus()

    const close = screen.getByRole('button', { name: /close route details/i })
    close.focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(card).toHaveFocus())
  })

  it('does not move focus for a route opened from the URL', async () => {
    window.history.replaceState({}, '', `/?route=${route.id}`)
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    const heading = await screen.findByRole('heading', { name: /south ridge loop/i })
    expect(heading).not.toHaveFocus()

    const close = screen.getByRole('button', { name: /close route details/i })
    close.focus()
    await user.keyboard('{Enter}')
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /south ridge loop/i })).toHaveFocus(),
    )
  })

  it('returns focus to the route list when a keyboard-close target is not listed', async () => {
    window.history.replaceState({}, '', `/?route=${remoteRoute.id}`)
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    await screen.findByRole('heading', { name: /remote route outside page/i })
    const close = screen.getByRole('button', { name: /close route details/i })
    close.focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(document.querySelector('.route-list')).toHaveFocus())
  })

  it('appends API pages through keyboard activation and keeps the selected route', async () => {
    vi.restoreAllMocks()
    const routeCalls: Array<Record<string, string>> = []
    const api = vi.spyOn(apiClient, 'GET').mockImplementation(((
      path: string,
      options?: unknown,
    ) => {
      if (path === '/api/v1/routes/') {
        const query =
          (options as { params?: { query?: Record<string, string> } })?.params?.query ?? {}
        routeCalls.push(query)
        return Promise.resolve({
          data:
            query.page === '2'
              ? { count: 3, next: null, previous: null, results: [secondRoute, thirdRoute] }
              : {
                  count: 3,
                  next: '/api/v1/routes/?page=2&page_size=100',
                  previous: null,
                  results: [route],
                },
          error: undefined,
        }) as never
      }
      if (path.includes('/geometry/'))
        return Promise.resolve({
          data: { id: route.id, slug: route.slug, title: route.title, geometry },
          error: undefined,
        }) as never
      if (path.includes('/viewport/'))
        return Promise.resolve({
          data: { mode: 'heatmap', zoom: 7, data_zoom: 7, cells: [], routes: [], truncated: false },
          error: undefined,
        }) as never
      return Promise.resolve({ data: remoteRoute, error: undefined }) as never
    }) as never)
    const user = userEvent.setup()
    render(<App />)
    await openPagedThread()

    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    expect(await screen.findByRole('heading', { name: /south ridge loop/i })).toBeInTheDocument()
    const loadMore = await screen.findByRole('button', { name: /load more routes/i })
    loadMore.focus()
    await user.keyboard('{Enter}')

    expect(await screen.findByRole('button', { name: /north ridge loop/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /third ridge loop/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /south ridge loop/i })).toBeInTheDocument()
    expect(window.location.search).toContain(`route=${route.id}`)
    expect(screen.getByText('3 of 3 routes loaded')).toHaveAttribute('role', 'status')
    expect(screen.getByText('All matching routes are loaded.')).toBeInTheDocument()
    expect(routeCalls).toEqual(
      expect.arrayContaining([expect.objectContaining({ page: '2', page_size: '100' })]),
    )
    expect(api).toHaveBeenCalledWith('/api/v1/routes/', {
      params: { query: { page: '2', page_size: '100' } },
      signal: expect.any(AbortSignal),
    })
  })

  it('shows completion when a later page is empty', async () => {
    vi.restoreAllMocks()
    const api = vi.spyOn(apiClient, 'GET').mockImplementation(((
      path: string,
      options?: unknown,
    ) => {
      if (path === '/api/v1/routes/') {
        const query =
          (options as { params?: { query?: Record<string, string> } })?.params?.query ?? {}
        return Promise.resolve({
          data:
            query.page === '2'
              ? { count: 1, next: null, previous: null, results: [] }
              : {
                  count: 1,
                  next: '/api/v1/routes/?page=2&page_size=100',
                  previous: null,
                  results: [route],
                },
          error: undefined,
        }) as never
      }
      if (path.includes('/viewport/'))
        return Promise.resolve({
          data: { mode: 'heatmap', zoom: 7, data_zoom: 7, cells: [], routes: [], truncated: false },
          error: undefined,
        }) as never
      return Promise.resolve({ data: remoteRoute, error: undefined }) as never
    }) as never)
    const user = userEvent.setup()
    render(<App />)
    await openPagedThread()
    await user.click(await screen.findByRole('button', { name: /load more routes/i }))
    expect(await screen.findByText('All matching routes are loaded.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /load more routes/i })).not.toBeInTheDocument()
    expect(api).toHaveBeenCalledWith('/api/v1/routes/', {
      params: { query: { page: '2', page_size: '100' } },
      signal: expect.any(AbortSignal),
    })
  })

  it('preserves loaded routes and retries a failed later page', async () => {
    vi.restoreAllMocks()
    let laterAttempt = 0
    vi.spyOn(apiClient, 'GET').mockImplementation(((path: string, options?: unknown) => {
      if (path === '/api/v1/routes/') {
        const query =
          (options as { params?: { query?: Record<string, string> } })?.params?.query ?? {}
        if (query.page === '2') {
          laterAttempt += 1
          return laterAttempt === 1
            ? Promise.reject(new Error('offline'))
            : (Promise.resolve({
                data: { count: 2, next: null, previous: null, results: [secondRoute] },
                error: undefined,
              }) as never)
        }
        return Promise.resolve({
          data: {
            count: 2,
            next: '/api/v1/routes/?page=2&page_size=100',
            previous: null,
            results: [route],
          },
          error: undefined,
        }) as never
      }
      if (path.includes('/viewport/'))
        return Promise.resolve({
          data: { mode: 'heatmap', zoom: 7, data_zoom: 7, cells: [], routes: [], truncated: false },
          error: undefined,
        }) as never
      return Promise.resolve({ data: remoteRoute, error: undefined }) as never
    }) as never)
    const user = userEvent.setup()
    render(<App />)
    await openPagedThread()
    await user.click(await screen.findByRole('button', { name: /load more routes/i }))
    expect(await screen.findByText('More routes could not be loaded.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /south ridge loop/i })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /retry loading routes/i }))
    expect(await screen.findByRole('button', { name: /north ridge loop/i })).toBeInTheDocument()
    expect(laterAttempt).toBe(2)
  })

  it('ignores a stale later-page response after a filter change', async () => {
    vi.restoreAllMocks()
    let resolveLater: ((value: unknown) => void) | undefined
    vi.spyOn(apiClient, 'GET').mockImplementation(((path: string, options?: unknown) => {
      if (path === '/api/v1/routes/') {
        const query =
          (options as { params?: { query?: Record<string, string> } })?.params?.query ?? {}
        if (query.page === '2')
          return new Promise((resolve) => {
            resolveLater = resolve
          }) as never
        if (query.search === 'new')
          return Promise.resolve({
            data: { count: 1, next: null, previous: null, results: [secondRoute] },
            error: undefined,
          }) as never
        return Promise.resolve({
          data: {
            count: 2,
            next: '/api/v1/routes/?page=2&page_size=100',
            previous: null,
            results: [route],
          },
          error: undefined,
        }) as never
      }
      if (path.includes('/viewport/'))
        return Promise.resolve({
          data: { mode: 'heatmap', zoom: 7, data_zoom: 7, cells: [], routes: [], truncated: false },
          error: undefined,
        }) as never
      return Promise.resolve({ data: remoteRoute, error: undefined }) as never
    }) as never)
    const user = userEvent.setup()
    render(<App />)
    await openPagedThread()
    await user.click(await screen.findByRole('button', { name: /load more routes/i }))
    fireEvent.change(screen.getByRole('searchbox', { name: /search routes/i }), {
      target: { value: 'new' },
    })
    expect(await screen.findByRole('button', { name: /north ridge loop/i })).toBeInTheDocument()
    resolveLater?.({
      data: { count: 2, next: null, previous: null, results: [remoteRoute] },
      error: undefined,
    })
    await waitFor(() =>
      expect(
        screen.queryByRole('button', { name: /remote route outside page/i }),
      ).not.toBeInTheDocument(),
    )
  })

  it('deduplicates a page and stops when its next link repeats', async () => {
    const pageTwo = '/api/v1/routes/?page=2&page_size=100'
    vi.restoreAllMocks()
    mockRoutePages((query) =>
      query.page === '2'
        ? { count: 3, next: pageTwo, previous: null, results: [secondRoute, secondRoute] }
        : { count: 3, next: pageTwo, previous: null, results: [route] },
    )
    const user = userEvent.setup()
    render(<App />)
    await openPagedThread()
    await user.click(await screen.findByRole('button', { name: /load more routes/i }))
    expect(screen.getAllByRole('button', { name: /north ridge loop/i })).toHaveLength(1)
    expect(await screen.findByText('The route results are incomplete.')).toBeInTheDocument()
    expect(screen.queryByText('All matching routes are loaded.')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /load more routes/i })).not.toBeInTheDocument()
  })

  it('stops a later page when its next link forms a cycle', async () => {
    const pageTwo = '/api/v1/routes/?page=2&page_size=100'
    const pageThree = '/api/v1/routes/?page=3&page_size=100'
    vi.restoreAllMocks()
    mockRoutePages((query) => {
      if (query.page === '2')
        return { count: 3, next: pageThree, previous: null, results: [secondRoute] }
      if (query.page === '3') return { count: 3, next: pageTwo, previous: null, results: [] }
      return { count: 3, next: pageTwo, previous: null, results: [route] }
    })
    const user = userEvent.setup()
    render(<App />)
    await openPagedThread()
    await user.click(await screen.findByRole('button', { name: /load more routes/i }))
    await user.click(await screen.findByRole('button', { name: /load more routes/i }))
    expect(await screen.findByText('The route results are incomplete.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /north ridge loop/i })).toBeInTheDocument()
    expect(screen.queryByText('All matching routes are loaded.')).not.toBeInTheDocument()
  })

  it('rejects a malformed next link without a pagination cursor', async () => {
    vi.restoreAllMocks()
    mockRoutePages(() => ({
      count: 2,
      next: '/api/v1/routes/?page_size=100',
      previous: null,
      results: [route],
    }))
    render(<App />)
    await openPagedThread()
    expect(await screen.findByText('The route results are incomplete.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /load more routes/i })).not.toBeInTheDocument()
    expect(screen.queryByText('All matching routes are loaded.')).not.toBeInTheDocument()
  })

  it('does not claim completion when the API count exceeds the loaded routes', async () => {
    vi.restoreAllMocks()
    mockRoutePages(() => ({ count: 2, next: null, previous: null, results: [route] }))
    render(<App />)
    await openPagedThread()
    expect(await screen.findByText('The route results are incomplete.')).toBeInTheDocument()
    expect(screen.getByText('1 of 2 routes loaded')).toBeInTheDocument()
    expect(screen.queryByText('All matching routes are loaded.')).not.toBeInTheDocument()
  })

  it('normalizes a lower initial count without claiming completion', async () => {
    vi.restoreAllMocks()
    mockRoutePages(() => ({
      count: 1,
      next: null,
      previous: null,
      results: [route, secondRoute],
    }))
    render(<App />)
    await openPagedThread()
    expect(await screen.findByText('The route results are incomplete.')).toBeInTheDocument()
    expect(screen.getByText('2 of 2 routes loaded')).toBeInTheDocument()
    expect(screen.queryByText('All matching routes are loaded.')).not.toBeInTheDocument()
  })

  it('normalizes a lower later-page count without claiming completion', async () => {
    const pageTwo = '/api/v1/routes/?page=2&page_size=100'
    vi.restoreAllMocks()
    mockRoutePages((query) =>
      query.page === '2'
        ? { count: 1, next: null, previous: null, results: [secondRoute] }
        : { count: 3, next: pageTwo, previous: null, results: [route] },
    )
    const user = userEvent.setup()
    render(<App />)
    await openPagedThread()
    await user.click(await screen.findByRole('button', { name: /load more routes/i }))
    expect(await screen.findByText('The route results are incomplete.')).toBeInTheDocument()
    expect(screen.getByText('2 of 2 routes loaded')).toBeInTheDocument()
    expect(screen.queryByText('All matching routes are loaded.')).not.toBeInTheDocument()
  })

  it('tracks detail and source interactions, resets on close, and keeps GPX disabled', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const beacon = vi.fn().mockReturnValue(true)
    Object.defineProperty(navigator, 'sendBeacon', { configurable: true, value: beacon })
    const user = userEvent.setup()
    render(<App />)

    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await screen.findByRole('heading', { name: /south ridge loop/i })
    await waitFor(() => expect(beacon).toHaveBeenCalledTimes(1))
    expect(beacon.mock.calls[0][1].toString()).toBe(`event=route_detail_view&route=${route.id}`)
    fireEvent.click(screen.getByRole('link', { name: /open mapy\.com route/i }))
    expect(beacon.mock.calls[1][1].toString()).toBe(`event=original_source_click&route=${route.id}`)
    expect(screen.getByRole('button', { name: /download gpx/i })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: /close route details/i }))
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await waitFor(() => expect(beacon).toHaveBeenCalledTimes(3))
    expect(beacon.mock.calls[2][1].toString()).toBe(`event=route_detail_view&route=${route.id}`)
  })

  it('sends text and numeric filters and can clear them', async () => {
    vi.restoreAllMocks()
    const api = mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    const search = screen.getByRole('searchbox', { name: /search routes/i })
    await user.type(search, 'ridge')
    const author = screen.getByLabelText('Author')
    await user.type(author, 'Jana')
    await waitFor(() => expect(window.location.search).toContain('q=ridge'))
    await user.click(screen.getByRole('button', { name: /clear filters/i }))
    expect(search).toHaveValue('')
    expect(author).toHaveValue('')
    expect(api).toHaveBeenCalled()
  })

  it('debounces rapid catalogue filters and aborts superseded list and viewport requests', async () => {
    vi.restoreAllMocks()
    const calls: Array<{
      path: string
      query: Record<string, unknown>
      signal: AbortSignal | undefined
    }> = []
    let initialListResolve: ((value: unknown) => void) | undefined
    let initialViewportResolve: ((value: unknown) => void) | undefined
    const api = vi.spyOn(apiClient, 'GET').mockImplementation(((
      path: string,
      options?: unknown,
    ) => {
      const request = options as {
        params?: { query?: Record<string, unknown> }
        signal?: AbortSignal
      }
      const query = request.params?.query ?? {}
      calls.push({ path, query, signal: request.signal })
      if (path === '/api/v1/routes/' && calls.filter((call) => call.path === path).length === 1)
        return new Promise((resolve) => {
          initialListResolve = resolve
        }) as never
      if (
        path.includes('/viewport/') &&
        calls.filter((call) => call.path.includes('/viewport/')).length === 1
      )
        return new Promise((resolve) => {
          initialViewportResolve = resolve
        }) as never
      if (path.includes('/viewport/'))
        return Promise.resolve({
          data: { mode: 'heatmap', zoom: 7, data_zoom: 7, cells: [], routes: [], truncated: false },
          error: undefined,
        }) as never
      return Promise.resolve({
        data: { count: 1, next: null, previous: null, results: [secondRoute] },
        error: undefined,
      }) as never
    }) as never)

    render(<App />)
    await waitFor(() =>
      expect(calls.filter((call) => call.path === '/api/v1/routes/')).toHaveLength(1),
    )
    await waitFor(() =>
      expect(calls.filter((call) => call.path.includes('/viewport/'))).toHaveLength(1),
    )

    fireEvent.change(screen.getByRole('searchbox', { name: /search routes/i }), {
      target: { value: 'r' },
    })
    fireEvent.change(screen.getByRole('searchbox', { name: /search routes/i }), {
      target: { value: 'ridge' },
    })
    fireEvent.change(screen.getByLabelText('Distance from (km)'), {
      target: { value: '0.5' },
    })
    fireEvent.change(screen.getByLabelText('Distance from (km)'), {
      target: { value: '1' },
    })

    await waitFor(() => {
      expect(
        calls.filter(
          (call) => call.query.search === 'ridge' && call.query.min_distance_m === '1000',
        ),
      ).toHaveLength(2)
    })
    expect(calls.filter((call) => call.path === '/api/v1/routes/')).toHaveLength(2)
    expect(calls.filter((call) => call.path.includes('/viewport/'))).toHaveLength(2)
    expect(calls[0].signal?.aborted).toBe(true)
    expect(calls[1].signal?.aborted).toBe(true)

    initialListResolve?.({
      data: { count: 1, next: null, previous: null, results: [route] },
      error: undefined,
    })
    initialViewportResolve?.({
      data: {
        mode: 'heatmap',
        zoom: 7,
        data_zoom: 7,
        cells: [],
        routes: [],
        truncated: false,
      },
      error: undefined,
    })
    expect(await screen.findByRole('button', { name: /north ridge loop/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /south ridge loop/i })).not.toBeInTheDocument()
    expect(api).toHaveBeenCalled()
  })

  it('restarts a cancelled request when a filter returns to its settled value', async () => {
    vi.restoreAllMocks()
    let initialListResolve: ((value: unknown) => void) | undefined
    let listCalls = 0
    const api = vi.spyOn(apiClient, 'GET').mockImplementation(((path: string) => {
      if (path === '/api/v1/routes/') {
        listCalls += 1
        if (listCalls === 1)
          return new Promise((resolve) => {
            initialListResolve = resolve
          }) as never
        return Promise.resolve({
          data: { count: 1, next: null, previous: null, results: [secondRoute] },
          error: undefined,
        }) as never
      }
      if (path.includes('/viewport/'))
        return Promise.resolve({
          data: { mode: 'heatmap', zoom: 7, data_zoom: 7, cells: [], routes: [], truncated: false },
          error: undefined,
        }) as never
      return Promise.resolve({ data: remoteRoute, error: undefined }) as never
    }) as never)

    render(<App />)
    await waitFor(() => expect(listCalls).toBe(1))
    const search = screen.getByRole('searchbox', { name: /search routes/i })
    fireEvent.change(search, { target: { value: 'r' } })
    fireEvent.change(search, { target: { value: '' } })

    await waitFor(() => expect(listCalls).toBe(2))
    initialListResolve?.({
      data: { count: 1, next: null, previous: null, results: [route] },
      error: undefined,
    })
    expect(await screen.findByRole('button', { name: /north ridge loop/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /south ridge loop/i })).not.toBeInTheDocument()
    expect(
      api.mock.calls.filter((call) => (call as [string])[0] === '/api/v1/routes/'),
    ).toHaveLength(2)
  })

  it('aborts an in-flight pagination request when the catalogue unmounts', async () => {
    vi.restoreAllMocks()
    let pageResolve: ((value: unknown) => void) | undefined
    let pageSignal: AbortSignal | undefined
    const api = vi.spyOn(apiClient, 'GET').mockImplementation(((
      path: string,
      options?: unknown,
    ) => {
      const request = options as {
        params?: { query?: Record<string, string> }
        signal?: AbortSignal
      }
      if (path === '/api/v1/routes/' && request.params?.query?.page === '2') {
        pageSignal = request.signal
        return new Promise((resolve) => {
          pageResolve = resolve
        }) as never
      }
      if (path === '/api/v1/routes/')
        return Promise.resolve({
          data: {
            count: 2,
            next: '/api/v1/routes/?page=2&page_size=100',
            previous: null,
            results: [route],
          },
          error: undefined,
        }) as never
      if (path.includes('/viewport/'))
        return Promise.resolve({
          data: { mode: 'heatmap', zoom: 7, data_zoom: 7, cells: [], routes: [], truncated: false },
          error: undefined,
        }) as never
      return Promise.resolve({ data: remoteRoute, error: undefined }) as never
    }) as never)

    const user = userEvent.setup()
    render(<App />)
    await openPagedThread()
    await user.click(await screen.findByRole('button', { name: /load more routes/i }))
    await screen.findByRole('button', { name: /loading more routes/i })
    cleanup()
    expect(pageSignal?.aborted).toBe(true)
    pageResolve?.({
      data: { count: 2, next: null, previous: null, results: [secondRoute] },
      error: undefined,
    })
    expect(api).toHaveBeenCalled()
  })

  it('persists non-geographic preferences while keeping the viewport in the URL', async () => {
    render(<App />)

    await waitFor(() => {
      const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}') as Record<string, unknown>
      expect(saved).toEqual(
        expect.objectContaining({
          filters: expect.any(Object),
          viewportOnly: true,
        }),
      )
      expect(saved).not.toHaveProperty('view')
      expect(saved).not.toHaveProperty('routeId')
    })
    expect(window.location.search).toContain('lng=16.6000')
    expect(window.location.search).toContain('lat=49.2000')
  })

  it("does not save the filters of someone else's link until the visitor changes them", async () => {
    window.history.replaceState({}, '', '/?dmin=80000')
    render(<App />)
    await waitFor(() => expect(window.location.search).toContain('lng='))
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull()
    fireEvent.change(screen.getByLabelText('Distance to (km)'), { target: { value: '9' } })
    await waitFor(() => {
      const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}')
      expect(saved.filters?.max_distance_m).toBe('9000')
    })
  })

  it('says that a removed route is gone instead of offering another try', async () => {
    vi.restoreAllMocks()
    const listed = mockApi(true).getMockImplementation()!
    vi.spyOn(apiClient, 'GET').mockImplementation(((path: string, options?: unknown) =>
      path.includes('{route_id}')
        ? Promise.resolve({ data: undefined, error: {}, response: { status: 404 } })
        : (listed as (...values: unknown[]) => unknown)(path, options)) as never)
    window.history.replaceState({}, '', `/?route=${remoteRoute.id}`)
    render(<App />)
    expect(
      await screen.findByRole('heading', { name: 'This route is no longer in the catalogue' }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /try again/i })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /back to results/i })).toBeInTheDocument()
  })

  it('resolves a selected route outside the current result page', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    window.history.replaceState({}, '', `/?route=${remoteRoute.id}`)
    render(<App />)
    expect(
      await screen.findByRole('heading', { name: /remote route outside page/i }),
    ).toBeInTheDocument()
  })

  it('updates the map camera and viewport mode from browser navigation', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    render(<App />)
    await waitFor(() => expect(MockMap.last?.jumpTo).toBeDefined())
    window.history.pushState({}, '', '/?lng=18&lat=50&z=10')
    window.dispatchEvent(new PopStateEvent('popstate'))
    expect(MockMap.last?.jumpTo).toHaveBeenCalledWith({ center: [18, 50], zoom: 10 })
    // "Only in map view" is on by default; turning it off is written to the URL.
    const viewportToggle = await screen.findByRole('checkbox', { name: /only in map view/i })
    expect(viewportToggle).toBeChecked()
    await userEvent.click(viewportToggle)
    expect(window.location.search).toContain('inview=0')
  })

  it('sends catalogue filters to the map and bounds to current-viewport lists', async () => {
    vi.restoreAllMocks()
    const api = mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    await user.type(await screen.findByRole('searchbox', { name: /search routes/i }), 'ridge')
    await waitFor(() => {
      expect(
        api.mock.calls.some((call) => {
          const [path, options] = call as [string, { params?: { query?: Record<string, unknown> } }]
          return path.includes('/viewport/') && options.params?.query?.search === 'ridge'
        }),
      ).toBe(true)
    })
    await user.click(screen.getByRole('checkbox', { name: /only in map view/i }))
    await waitFor(() => {
      expect(
        api.mock.calls.some((call) => {
          const [path, options] = call as [string, { params?: { query?: Record<string, unknown> } }]
          const query = options.params?.query ?? {}
          // Snapped outward to the tile grid, so nearby views share one cacheable URL.
          return (
            path === '/api/v1/routes/' &&
            Number(query.west) <= 16 &&
            Number(query.west) > 15 &&
            Number(query.east) >= 17
          )
        }),
      ).toBe(true)
    })
  })

  it('retries a failed catalogue request and recovers', async () => {
    vi.restoreAllMocks()
    let online = false
    const api = vi.spyOn(apiClient, 'GET').mockImplementation(((path: string) => {
      if (!online)
        return Promise.resolve({ data: undefined, error: { detail: 'offline' } }) as never
      if (path.includes('/viewport/'))
        return Promise.resolve({
          data: { mode: 'heatmap', zoom: 7, cells: [], routes: [], truncated: false },
          error: undefined,
        }) as never
      return Promise.resolve({
        data: { count: 1, next: null, previous: null, results: [route] },
        error: undefined,
      }) as never
    }) as never)
    const user = userEvent.setup()
    render(<App />)
    expect(await screen.findByText(/lost the archive connection/i)).toBeInTheDocument()
    const before = api.mock.calls.length
    online = true
    await user.click(screen.getByRole('button', { name: /^retry$/i }))
    expect(await screen.findByRole('button', { name: /south ridge loop/i })).toBeInTheDocument()
    expect(api.mock.calls.length).toBeGreaterThan(before)
  })

  it('shows independent route-detail errors with targeted retries', async () => {
    vi.restoreAllMocks()
    let metadataOnline = false
    let geometryOnline = false
    const api = vi.spyOn(apiClient, 'GET').mockImplementation(((path: string) => {
      if (path.includes('/geometry/')) {
        return (
          geometryOnline
            ? Promise.resolve({
                data: {
                  id: remoteRoute.id,
                  slug: remoteRoute.slug,
                  title: remoteRoute.title,
                  geometry,
                },
                error: undefined,
              })
            : Promise.resolve({ data: undefined, error: { detail: 'geometry offline' } })
        ) as never
      }
      if (path.includes('/{route_id}/')) {
        return (
          metadataOnline
            ? Promise.resolve({ data: remoteRoute, error: undefined })
            : Promise.resolve({ data: undefined, error: { detail: 'metadata offline' } })
        ) as never
      }
      if (path.includes('/viewport/'))
        return Promise.resolve({
          data: { mode: 'heatmap', zoom: 7, cells: [], routes: [], truncated: false },
          error: undefined,
        }) as never
      return Promise.resolve({
        data: { count: 0, next: null, previous: null, results: [] },
        error: undefined,
      }) as never
    }) as never)
    const user = userEvent.setup()
    window.history.replaceState({}, '', `/?route=${remoteRoute.id}`)
    render(<App />)
    expect(await screen.findByText(/route details are unavailable/i)).toBeInTheDocument()

    metadataOnline = true
    geometryOnline = true
    const geometryCalls = () =>
      api.mock.calls.filter((call) => (call as [string])[0].includes('/geometry/')).length
    const before = geometryCalls()
    await user.click(screen.getByRole('button', { name: /^try again$/i }))
    expect(
      await screen.findByRole('heading', { name: /remote route outside page/i }),
    ).toBeInTheDocument()
    await waitFor(() => expect(geometryCalls()).toBe(before + 1))
    expect(screen.queryByRole('button', { name: /^try again$/i })).not.toBeInTheDocument()
  })

  it('opens a shared link on its route without loading the default view first', async () => {
    vi.restoreAllMocks()
    const api = mockApi(true)
    const answer = api.getMockImplementation() as unknown as (
      path: string,
      options: unknown,
    ) => unknown
    let sendGeometry = () => {}
    api.mockImplementation(((path: string, options: unknown) =>
      path.includes('/geometry/')
        ? new Promise((resolve) => {
            sendGeometry = () => resolve(answer(path, options))
          })
        : answer(path, options)) as never)
    const viewportCalls = () =>
      api.mock.calls.filter((call) => String((call as unknown[])[0]).includes('/viewport/')).length
    window.history.replaceState({}, '', `/?route=${route.id}`)
    render(<App />)
    await waitFor(() =>
      expect(document.querySelector('.map-canvas')).toHaveAttribute('data-map-ready', 'true'),
    )
    expect(viewportCalls()).toBe(0)

    sendGeometry()
    await waitFor(() =>
      expect(MockMap.last?.fitBounds).toHaveBeenCalledWith(
        expect.any(Array),
        expect.objectContaining({ duration: 0 }),
      ),
    )
    await waitFor(() => expect(viewportCalls()).toBeGreaterThan(0))
  })

  it('frames selected routes against open and collapsed mobile sheets', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const originalWidth = window.innerWidth
    const originalHeight = window.innerHeight
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 844 })
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await waitFor(() => expect(MockMap.last?.fitBounds).toHaveBeenCalled())
    // A route picked from the list opens half way up, the route framed above it.
    expect(screen.getByTestId('sheet-position')).toHaveAttribute('data-position', 'half')
    const sheetToggle = screen.getByRole('button', { name: /expand routes/i })
    expect(sheetToggle).toBeDisabled()
    const openCall = MockMap.last?.fitBounds.mock.calls.at(-1)
    expect(openCall?.[1].padding.bottom).toBe(844 * 0.5 + 24)
    expect(80 + Number(openCall?.[1].padding.bottom)).toBeLessThan(844)
    // Folding the detail keeps the route selected and frames it above the collapsed sheet.
    await user.click(screen.getByRole('button', { name: /expand panel/i }))
    expect(screen.getByTestId('sheet-position')).toHaveAttribute('data-position', 'full')
    await user.click(screen.getByRole('button', { name: /collapse panel/i }))
    expect(screen.getByRole('heading', { name: /south ridge loop/i })).toBeInTheDocument()
    await waitFor(() =>
      expect(MockMap.last?.fitBounds.mock.calls.at(-1)?.[1].padding.bottom).toBe(84 + 24),
    )
    await user.click(screen.getByRole('button', { name: /expand panel/i }))
    expect(screen.getByTestId('sheet-position')).toHaveAttribute('data-position', 'half')

    await user.click(screen.getByRole('button', { name: /close route details/i }))
    expect(screen.getByRole('button', { name: /show routes/i })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: /show routes/i }))
    expect(screen.getByRole('button', { name: /expand routes/i })).toBeInTheDocument()
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 667 })
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await waitFor(() => {
      const commonPhoneCall = MockMap.last?.fitBounds.mock.calls.at(-1)
      const bottom = Number(commonPhoneCall?.[1].padding.bottom)
      expect(bottom).toBe(667 * 0.5 + 24)
      expect(80 + bottom).toBeLessThan(667)
    })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalWidth })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalHeight })
  })

  it('groups routes by forum thread and opens one thread on the list and the map', async () => {
    vi.restoreAllMocks()
    const api = mockApi(true)
    const listBacked = vi.mocked(fetchThreadGroups).getMockImplementation()
    vi.mocked(fetchThreadGroups).mockImplementation(
      async () =>
        ({
          data: {
            count: 1,
            next: null,
            previous: null,
            route_count: 2,
            results: [
              {
                thread: { id: 7, title: 'MTB Brnensko III', url: 'https://f.test/7' },
                route_count: 2,
                min_distance_m: '8000.00',
                max_distance_m: '31000.00',
                bounds: [16.5, 49.1, 16.8, 49.3],
                route: null,
              },
            ],
          },
          error: undefined,
        }) as never,
    )
    const user = userEvent.setup()
    render(<App />)
    const group = await screen.findByRole('button', { name: /mtb brnensko iii: show 2 routes/i })
    expect(group).toHaveTextContent('8.0–31.0 km')
    expect(screen.getByText('2 routes', { selector: '.results-count' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /south ridge loop/i })).not.toBeInTheDocument()

    await user.click(group)
    expect(await screen.findByRole('button', { name: /south ridge loop/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'MTB Brnensko III' })).toBeInTheDocument()
    const calls = api.mock.calls as unknown as Array<[string, { params?: { query?: object } }]>
    const query = (path: string) =>
      calls.filter(([called]) => called === path).map(([, options]) => options?.params?.query)
    // The open thread's routes, all of them, on the list and alone on the map.
    expect(query('/api/v1/routes/').at(-1)).toEqual(expect.objectContaining({ thread: '7' }))
    expect(query('/api/v1/routes/').at(-1)).not.toHaveProperty('west')
    await waitFor(() =>
      expect(query('/api/v1/routes/viewport/').at(-1)).toEqual(
        expect.objectContaining({ thread: 7 }),
      ),
    )
    expect(MockMap.last?.fitBounds).toHaveBeenCalledWith(
      [
        [16.5, 49.1],
        [16.8, 49.3],
      ],
      expect.any(Object),
    )

    await user.click(screen.getByRole('button', { name: /all threads/i }))
    expect(
      await screen.findByRole('button', { name: /mtb brnensko iii: show 2 routes/i }),
    ).toBeInTheDocument()

    // Back and forward move between the thread and the list instead of leaving the site.
    window.history.forward()
    expect(await screen.findByRole('heading', { name: 'MTB Brnensko III' })).toBeInTheDocument()
    window.history.back()
    expect(
      await screen.findByRole('button', { name: /mtb brnensko iii: show 2 routes/i }),
    ).toBeInTheDocument()
    window.history.forward()
    expect(await screen.findByRole('heading', { name: 'MTB Brnensko III' })).toBeInTheDocument()
    if (listBacked) vi.mocked(fetchThreadGroups).mockImplementation(listBacked)
  })

  it('offers matches outside the map view when the view holds none', async () => {
    const listBacked = vi.mocked(fetchThreadGroups).getMockImplementation()
    const group = (id: number, bounds: number[]) => ({
      thread: { id, title: `Beskydy ${id}`, url: `https://f.test/${id}` },
      route_count: 2,
      min_distance_m: '8000.00',
      max_distance_m: '31000.00',
      bounds,
      route: null,
    })
    vi.mocked(fetchThreadGroups).mockImplementation(async (query) => {
      const results =
        'west' in query
          ? []
          : [group(1, [18.1, 49.4, 18.4, 49.6]), group(2, [18.3, 49.3, 18.7, 49.5])]
      return {
        data: {
          count: results.length,
          next: null,
          previous: null,
          route_count: results.length * 2,
          results,
        },
        error: undefined,
      } as never
    })
    const user = userEvent.setup()
    render(<App />)
    expect(await screen.findByText('Nothing in this part of the map.')).toBeInTheDocument()
    await user.click(screen.getAllByRole('button', { name: 'Show 4 routes' })[0])
    expect(MockMap.last?.fitBounds).toHaveBeenCalledWith(
      [
        [18.1, 49.3],
        [18.7, 49.6],
      ],
      expect.any(Object),
    )
    if (listBacked) vi.mocked(fetchThreadGroups).mockImplementation(listBacked)
  })

  it('moves the map to a town typed in the search', async () => {
    const user = userEvent.setup()
    render(<App />)
    const search = screen.getByRole('searchbox')
    await user.type(search, 'berou')
    await user.click(await screen.findByRole('button', { name: 'Around Beroun' }))
    expect(MockMap.last?.fitBounds).toHaveBeenCalledWith(
      [
        [expect.closeTo(13.87), expect.closeTo(49.83)],
        [expect.closeTo(14.27), expect.closeTo(50.09)],
      ],
      expect.any(Object),
    )
    expect(search).toHaveValue('')
    expect(screen.queryByRole('list', { name: 'Towns' })).not.toBeInTheDocument()

    // Enter takes a whole name; a started one stays a text search.
    await user.type(search, 'trutno')
    await screen.findByRole('button', { name: 'Around Trutnov' })
    await user.keyboard('{Enter}')
    expect(search).toHaveValue('trutno')
    await user.keyboard('v{Enter}')
    expect(search).toHaveValue('')
    expect(MockMap.last?.fitBounds).toHaveBeenCalledTimes(2)
  })

  it('persists state in a compact shareable URL', () => {
    writeUrl(
      {
        search: 'river walk',
        author: '',
        year: '',
        category: 'gravel',
        min_distance_m: '',
        max_distance_m: '',
        min_ascent_m: '200',
        max_ascent_m: '',
      },
      { longitude: 16.6, latitude: 49.2, zoom: 8 },
      route.id,
      'replace',
    )
    expect(window.location.search).toContain('q=river+walk')
    expect(window.location.search).toContain('category=gravel')
    expect(window.location.search).toContain('route=')
  })

  it('handles a cleared selection and a recoverable API error', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await user.click(await screen.findByRole('button', { name: /close route details/i }))
    expect(screen.queryByRole('heading', { name: /south ridge loop/i })).not.toBeInTheDocument()
    vi.restoreAllMocks()
    mockApi()
    render(<App />)
    expect(await screen.findByText(/lost the archive connection/i)).toBeInTheDocument()
  })

  it('synchronizes map click overlap and panel state', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    const card = await screen.findByRole('button', { name: /south ridge loop/i })
    await user.click(card)
    await waitFor(() => expect(Object.keys(MockMap.last?.sources ?? {})).toHaveLength(5))
    const map = MockMap.last!
    const secondId = secondRoute.id
    map.features = [{ properties: { routeId: route.id } }, { properties: { routeId: secondId } }]
    map.handlers.moveend?.()
    map.handlers.click?.({ point: { x: 1, y: 1 } } as never)
    expect(await screen.findByText('1 / 2')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /next overlapping route/i }))
    expect(await screen.findByText('2 / 2')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /hide routes/i }))
    expect(screen.getByRole('button', { name: /show routes/i })).toBeInTheDocument()
  })

  it('keeps keyboard hover and selection indicators synchronized with the map', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    const card = await screen.findByRole('button', { name: /south ridge loop/i })
    await user.hover(card)
    expect(card).toHaveClass('is-hovered')
    expect(document.querySelector('.map-canvas')).toHaveAttribute('data-hovered-route', route.id)
    await user.unhover(card)
    expect(card).not.toHaveClass('is-hovered')
    await user.click(card)
    expect(card).toHaveClass('is-selected')
    expect(card).toHaveAttribute('aria-current', 'true')
    expect(card.querySelector('.route-card-strip')).toBeInTheDocument()
  })

  it('offers collapsed, half, and full mobile sheet positions', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const originalWidth = window.innerWidth
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 })
    const user = userEvent.setup()
    render(<App />)
    const sheetToggle = screen.getByRole('button', { name: /show routes/i })
    expect(screen.getByTestId('sheet-position')).toHaveAttribute('data-position', 'collapsed')
    await user.click(sheetToggle)
    expect(screen.getByTestId('sheet-position')).toHaveAttribute('data-position', 'half')
    expect(screen.getByRole('button', { name: /expand routes/i })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /expand routes/i }))
    expect(screen.getByTestId('sheet-position')).toHaveAttribute('data-position', 'full')
    await user.click(screen.getByRole('button', { name: /hide routes/i }))
    expect(screen.getByTestId('sheet-position')).toHaveAttribute('data-position', 'collapsed')
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalWidth })
  })

  it('reports the base map only when it stays empty, never the overlay', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    render(<App />)
    await waitFor(() => expect(MockMap.last?.handlers.error).toBeDefined())
    const { error, data } = MockMap.last!.handlers as Record<string, (event: unknown) => void>
    const fail = (sourceId: string) => act(() => error({ sourceId, error: new Error('tile') }))
    const message = () => screen.queryByText(/map tiles are unavailable/i)
    for (let tile = 0; tile < 20; tile += 1) fail('cycling')
    fail('osm')
    expect(message()).not.toBeInTheDocument()
    for (let tile = 0; tile < 3; tile += 1) fail('osm')
    expect(message()).toBeInTheDocument()
    act(() => data({ sourceId: 'browse-routes', tile: {} }))
    expect(message()).toBeInTheDocument()
    act(() => data({ sourceId: 'osm', tile: {} }))
    expect(message()).not.toBeInTheDocument()
  })

  it('leaves the map alone when the sheet moves after the visitor zoomed into the route', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const originalWidth = window.innerWidth
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 })
    try {
      const user = userEvent.setup()
      render(<App />)
      await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
      const map = MockMap.last!
      await waitFor(() => expect(map.fitBounds).toHaveBeenCalled())
      const framed = map.fitBounds.mock.calls.length
      await user.click(screen.getByRole('button', { name: /expand panel/i }))
      expect(map.fitBounds.mock.calls.length).toBe(framed + 1)
      const { movestart } = map.handlers as Record<string, (event: unknown) => void>
      act(() => movestart({ originalEvent: {} }))
      await user.click(screen.getByRole('button', { name: /collapse panel/i }))
      expect(map.fitBounds.mock.calls.length).toBe(framed + 1)
    } finally {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalWidth })
    }
  })

  it('goes back to the list and the map view a route was opened from', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const originalWidth = window.innerWidth
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 })
    try {
      const user = userEvent.setup()
      render(<App />)
      const sheet = screen.getByTestId('sheet-position')
      const card = await screen.findByRole('button', { name: /south ridge loop/i })
      await user.click(screen.getByRole('button', { name: /show routes/i }))
      await user.click(screen.getByRole('button', { name: /expand routes/i }))
      const map = MockMap.last!
      const { moveend } = map.handlers
      await user.click(card)
      expect(sheet).toHaveAttribute('data-position', 'half')
      map.getZoom = () => 13
      act(() => moveend())
      expect(window.location.search).toContain('z=13.00')
      const jumpTo = map.jumpTo
      jumpTo.mockClear()
      await user.click(screen.getByRole('button', { name: /back to results/i }))
      await waitFor(() => expect(sheet).toHaveAttribute('data-position', 'full'))
      expect(jumpTo).toHaveBeenCalledTimes(1)
      expect(window.location.search).toContain('z=7.50')
      // Closing the detail leaves the map on the route.
      await user.click(card)
      const entries = window.history.length
      map.getZoom = () => 12
      act(() => moveend())
      await user.click(screen.getByRole('button', { name: /close route details/i }))
      await waitFor(() => expect(sheet).toHaveAttribute('data-position', 'collapsed'))
      expect(jumpTo).toHaveBeenCalledTimes(1)
      await waitFor(() => expect(window.location.search).toContain('z=12.00'))
      // The closed routes left no entries behind: the next one takes the place of the last.
      await user.click(card)
      expect(window.history.length).toBe(entries)
    } finally {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalWidth })
    }
  })

  it('covers numeric filters, history navigation, and retry', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    await user.type(await screen.findByLabelText('Distance from (km)'), '1')
    await user.type(screen.getByLabelText('Distance to (km)'), '80')
    await user.type(screen.getByLabelText('Climb from (m)'), '100')
    await user.type(screen.getByLabelText('Climb to (m)'), '1000')
    expect(screen.queryByLabelText('Category')).not.toBeInTheDocument()
    window.dispatchEvent(new PopStateEvent('popstate'))
    vi.restoreAllMocks()
    mockApi()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /^retry$/i }))
  })

  it('keeps category UI disabled by default and enables it from the build flag', async () => {
    expect(categoriesEnabled()).toBe(false)
    expect(screen.queryByLabelText('Category')).not.toBeInTheDocument()
    vi.stubEnv('VITE_ENABLE_CATEGORIES', 'true')
    expect(categoriesEnabled()).toBe(true)
    vi.restoreAllMocks()
    mockApi(true)
    render(<App />)
    expect(await screen.findByLabelText('Category')).toBeInTheDocument()
    // The list loads once the map reports its bounds.
    expect((await screen.findAllByText('Gravel')).length).toBeGreaterThan(0)
    expect(screen.queryByText(/coming soon/i)).not.toBeInTheDocument()
    vi.unstubAllEnvs()
  })

  it('does not send a parsed category to APIs while category support is disabled', async () => {
    window.history.replaceState({}, '', '/?category=gravel')
    vi.restoreAllMocks()
    const api = mockApi(true)
    render(<App />)
    await waitFor(() => expect(api).toHaveBeenCalled())
    expect(api.mock.calls.every((call) => !JSON.stringify(call).includes('gravel'))).toBe(true)
    window.history.pushState({}, '', '/?category=gravel&author=Jana')
    window.dispatchEvent(new PopStateEvent('popstate'))
    await waitFor(() => expect(api.mock.calls.length).toBeGreaterThan(2))
    expect(api.mock.calls.every((call) => !JSON.stringify(call).includes('gravel'))).toBe(true)
  })

  it('keeps route detail content in the accessible atlas order', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    const detail = await screen.findByRole('region', { name: /selected route/i }).catch(() => null)
    const section = detail ?? document.querySelector('.route-detail')
    expect(section).toBeTruthy()
    const text = section?.textContent ?? ''
    expect(text.indexOf('South ridge loop')).toBeLessThan(text.indexOf('Distance'))
    // The actions sit right under the figures, above the profile.
    expect(text.indexOf('Distance')).toBeLessThan(text.indexOf('Share route'))
    expect(text.indexOf('Share route')).toBeLessThan(text.indexOf('Elevation profile'))
    expect(text.indexOf('Elevation profile')).toBeLessThan(text.indexOf('Source on Bike-Forum'))
    expect(text.indexOf('Source on Bike-Forum')).toBeLessThan(text.indexOf('Report a problem'))
    // Kilometres, as in the route list, and a profile stretched to the full width.
    expect(text).toContain('42.0 km')
    expect(text).not.toContain('42000 m')
    expect(section?.querySelector('.elevation-profile svg')).toHaveAttribute(
      'preserveAspectRatio',
      'none',
    )
  })

  it('switches and persists Czech copy while updating route metadata', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await screen.findByRole('heading', { name: /south ridge loop/i })
    expect(document.title).toContain('South ridge loop')
    await user.click(screen.getByRole('button', { name: /change language/i }))
    expect(document.documentElement.lang).toBe('cs')
    expect(screen.getByRole('heading', { name: /trasy v okolí/i })).toBeInTheDocument()
    expect(localStorage.getItem('bikemapy:language')).toBe('cs')
  })

  it('offers a permanent link and an accessible report dialog', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await user.click(await screen.findByRole('button', { name: /share route/i }))
    expect(await screen.findByText(/link copied|copy unavailable/i)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /report a problem/i }))
    expect(
      screen.getByRole('dialog', { name: /report a problem with this route/i }),
    ).toBeInTheDocument()
    expect(screen.getByRole('group', { name: /complete the security check/i })).toBeInTheDocument()
    expect(document.activeElement).toBe(
      screen.getByRole('textbox', { name: /what should we check/i }),
    )
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /report a problem/i }))
    await user.type(
      screen.getByRole('textbox', { name: /what should we check/i }),
      'Wrong geometry',
    )
    await user.click(screen.getByRole('button', { name: /report unavailable/i }))
    expect(screen.getByText(/no report was submitted/i)).toBeInTheDocument()
  })

  it('hands the link to the apps of a phone and copies it when that fails', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const share = vi.fn().mockRejectedValueOnce(new DOMException('closed', 'AbortError'))
    const matchMedia = window.matchMedia
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    window.matchMedia = vi.fn((query: string) => ({
      matches: query === '(pointer: coarse)',
    })) as never
    try {
      const user = userEvent.setup()
      render(<App />)
      await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
      const button = await screen.findByRole('button', { name: 'Share route' })
      await user.click(button)
      expect(share).toHaveBeenCalledWith({
        title: 'South ridge loop',
        url: expect.stringContaining('route='),
      })
      expect(button).toHaveTextContent('Share route')
      share.mockRejectedValueOnce(new DOMException('no', 'NotAllowedError'))
      await user.click(button)
      expect(button).toHaveTextContent('Link copied')
    } finally {
      delete (navigator as { share?: unknown }).share
      window.matchMedia = matchMedia
    }
  })

  it('submits a localized report and shows the review-queue outcome', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const fetchMock = vi
      .fn()
      .mockResolvedValue({ ok: true, json: async () => ({ status: 'received' }) })
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await user.click(await screen.findByRole('button', { name: /report a problem/i }))
    await user.selectOptions(screen.getByRole('combobox', { name: /reason/i }), 'rights_holder')
    await user.type(
      screen.getByRole('textbox', { name: /what should we check/i }),
      'Please review rights.',
    )
    fireEvent.change(document.querySelector('input[name="turnstile_token"]')!, {
      target: { value: 'verified-token' },
    })
    await user.click(screen.getByRole('button', { name: /send report/i }))
    expect(await screen.findByText(/entered the review queue/i)).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/reports/'),
      expect.objectContaining({ method: 'POST' }),
    )
    expect(JSON.parse(fetchMock.mock.calls[0][1].body as string).website).toBe('')
  })

  it('sends a filled honeypot and surfaces the rejected outcome', async () => {
    vi.restoreAllMocks()
    mockApi(true)
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({ detail: 'Unable to submit this report.' }),
    })
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await user.click(await screen.findByRole('button', { name: /report a problem/i }))
    await user.type(
      screen.getByRole('textbox', { name: /what should we check/i }),
      'Automated text.',
    )
    fireEvent.change(document.querySelector('input[name="turnstile_token"]')!, {
      target: { value: 'verified-token' },
    })
    fireEvent.change(document.querySelector('input[name="website"]')!, {
      target: { value: 'https://bot.example' },
    })
    await user.click(screen.getByRole('button', { name: /send report/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/security verification failed/i)
    expect(JSON.parse(fetchMock.mock.calls[0][1].body as string).website).toBe(
      'https://bot.example',
    )
  })

  it('says when the security check is blocked and keeps the text for another try', async () => {
    vi.restoreAllMocks()
    vi.stubEnv('VITE_TURNSTILE_SITE_KEY', 'test-site-key')
    mockApi(true)
    vi.stubGlobal('turnstile', undefined)
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await user.click(await screen.findByRole('button', { name: /report a problem/i }))
    const first = document.querySelector('script[data-turnstile]')!
    fireEvent.error(first)
    const message = () => screen.getByRole('textbox', { name: /what should we check/i })
    await user.type(message(), 'The route needs a review.')
    await user.click(screen.getByRole('button', { name: /send report/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/did not load/i)

    await user.keyboard('{Escape}')
    await user.click(screen.getByRole('button', { name: /report a problem/i }))
    expect(message()).toHaveValue('The route needs a review.')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    const second = document.querySelectorAll('script[data-turnstile]')
    expect(second).toHaveLength(1)
    expect(second[0]).not.toBe(first)
  })

  it('resets consumed Turnstile tokens and allows a duplicate report retry', async () => {
    vi.restoreAllMocks()
    vi.stubEnv('VITE_TURNSTILE_SITE_KEY', 'test-site-key')
    mockApi(true)
    type MockResponse = {
      ok: boolean
      status: number
      json: () => Promise<Record<string, string>>
    }
    let releaseFirstResponse!: (response: MockResponse) => void
    const firstResponse = new Promise<MockResponse>((resolve) => {
      releaseFirstResponse = resolve
    })
    const fetchMock = vi
      .fn()
      .mockReturnValueOnce(firstResponse)
      .mockResolvedValueOnce({
        ok: false,
        status: 429,
        json: async () => ({ detail: 'Report rate limit reached.' }),
      })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ status: 'received' }) })
    vi.stubGlobal('fetch', fetchMock)
    const turnstileReset = vi.fn()
    vi.stubGlobal('turnstile', {
      render: vi.fn(() => 'test-widget'),
      reset: turnstileReset,
    })
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await user.click(await screen.findByRole('button', { name: /report a problem/i }))
    await waitFor(() => expect(turnstileReset).not.toHaveBeenCalled())
    const token = document.querySelector<HTMLInputElement>('input[name="turnstile_token"]')!
    await user.type(
      screen.getByRole('textbox', { name: /what should we check/i }),
      'The route needs a review.',
    )
    fireEvent.change(token, { target: { value: 'consumed-token' } })
    const submit = screen.getByRole('button', { name: /send report/i })
    const submission = user.click(submit)
    await waitFor(() => expect(submit).toBeDisabled())
    const outsideFocusTarget = document.createElement('button')
    document.body.append(outsideFocusTarget)
    outsideFocusTarget.focus()
    expect(document.activeElement).toBe(outsideFocusTarget)
    releaseFirstResponse({
      ok: false,
      status: 409,
      json: async () => ({ detail: 'A matching report was already submitted.' }),
    })
    await submission
    outsideFocusTarget.remove()

    expect(await screen.findByRole('alert')).toHaveTextContent(/already submitted/i)
    expect(turnstileReset).toHaveBeenCalledWith('test-widget')
    expect(token).toHaveValue('')
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /send report/i }))

    fireEvent.change(token, { target: { value: 'rate-limited-token' } })
    await user.click(screen.getByRole('button', { name: /send report/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/limit was reached/i)
    expect(turnstileReset).toHaveBeenCalledTimes(2)
    expect(token).toHaveValue('')

    fireEvent.change(token, { target: { value: 'fresh-token' } })
    await user.click(screen.getByRole('button', { name: /send report/i }))
    expect(await screen.findByText(/entered the review queue/i)).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(JSON.parse(fetchMock.mock.calls[2][1].body as string).message).toBe(
      'The route needs a review.',
    )
    expect(JSON.parse(fetchMock.mock.calls[2][1].body as string).turnstile_token).toBe(
      'fresh-token',
    )
  })

  it('resets Turnstile after verification and network failures while preserving fields', async () => {
    vi.restoreAllMocks()
    vi.stubEnv('VITE_TURNSTILE_SITE_KEY', 'test-site-key')
    mockApi(true)
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        status: 400,
        json: async () => ({ detail: 'Security verification failed.' }),
      })
      .mockRejectedValueOnce(new Error('offline'))
    vi.stubGlobal('fetch', fetchMock)
    const turnstileReset = vi.fn()
    vi.stubGlobal('turnstile', {
      render: vi.fn(() => 'test-widget'),
      reset: turnstileReset,
    })
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await user.click(await screen.findByRole('button', { name: /report a problem/i }))
    const message = screen.getByRole('textbox', { name: /what should we check/i })
    const token = document.querySelector<HTMLInputElement>('input[name="turnstile_token"]')!
    await user.type(message, 'Please check this route.')
    fireEvent.change(token, { target: { value: 'expired-token' } })
    await user.click(screen.getByRole('button', { name: /send report/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/security verification failed/i)
    expect(token).toHaveValue('')
    expect(message).toHaveValue('Please check this route.')

    fireEvent.change(token, { target: { value: 'network-token' } })
    await user.click(screen.getByRole('button', { name: /send report/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not be submitted/i)
    expect(token).toHaveValue('')
    expect(message).toHaveValue('Please check this route.')
    expect(turnstileReset).toHaveBeenCalledTimes(2)
  })

  it('reports field validation without consuming a valid Turnstile token', async () => {
    vi.restoreAllMocks()
    vi.stubEnv('VITE_TURNSTILE_SITE_KEY', 'test-site-key')
    mockApi(true)
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const turnstileReset = vi.fn()
    vi.stubGlobal('turnstile', {
      render: vi.fn(() => 'test-widget'),
      reset: turnstileReset,
    })
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /south ridge loop/i }))
    await user.click(await screen.findByRole('button', { name: /report a problem/i }))
    const token = document.querySelector<HTMLInputElement>('input[name="turnstile_token"]')!
    fireEvent.change(token, { target: { value: 'still-valid-token' } })
    await user.click(screen.getByRole('button', { name: /send report/i }))
    expect(screen.getByRole('alert')).toHaveTextContent(/check the required fields/i)
    expect(fetchMock).not.toHaveBeenCalled()
    expect(turnstileReset).not.toHaveBeenCalled()
    expect(token).toHaveValue('still-valid-token')
  })
})

describe('route snapshot', () => {
  const VERSION = '0123456789abcdef'
  const snapshotFetch = (pointer: { ok: boolean; body?: unknown } = { ok: true }) =>
    vi.fn(async (url: string) => {
      if (url.endsWith('/snapshot/current.json'))
        return {
          ok: pointer.ok,
          status: pointer.ok ? 200 : 404,
          json: async () =>
            pointer.body ?? {
              version: VERSION,
              tiles: `v/${VERSION}/routes.pmtiles`,
              ids: `v/${VERSION}/ids.json`,
              routes: 2,
            },
        }
      return { ok: true, status: 200, json: async () => [route.id, secondRoute.id] }
    })
  const viewportCalls = () =>
    (vi.mocked(apiClient.GET).mock.calls as unknown as [string, unknown][]).filter(([path]) =>
      path.includes('/viewport/'),
    )
  // What a first visit shows: routes of at least 5 km.
  const FIVE_KM = ['all', ['has', 'd'], ['>=', ['get', 'd'], 5000]]

  beforeEach(() => {
    MockMap.last = undefined
    MockMap.baseTilesHang = false
    localStorage.clear()
    window.history.replaceState({}, '', '/')
    vi.stubEnv('VITE_ROUTE_SNAPSHOT', 'true')
    mockApi(true)
  })
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
  })

  it('draws the unfiltered map from the snapshot and selects a clicked route', async () => {
    const fetchMock = snapshotFetch()
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)
    await waitFor(() => expect(MockMap.last?.sources['route-snapshot']).toBeDefined())
    const map = MockMap.last!
    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/snapshot/current.json',
      expect.anything(),
    )
    expect(fetchMock).toHaveBeenCalledWith(
      `http://localhost:8000/snapshot/v/${VERSION}/ids.json`,
      expect.anything(),
    )
    // Under the hover and the selected route, like the API's lines.
    expect(map.layerOrder).toContainEqual({ id: 'snapshot-routes', before: 'hovered-route' })
    expect(map.layerOrder).toContainEqual({
      id: 'snapshot-hovered',
      before: 'selected-route-halo',
    })
    await waitFor(() => expect(map.layout['snapshot-routes']?.visibility).toBe('visible'))
    expect(document.querySelector('.map-canvas')).toHaveAttribute('data-map-snapshot', VERSION)
    expect(map.filters['snapshot-routes']).toEqual(FIVE_KM)
    expect(viewportCalls()).toHaveLength(0)

    // A feature's id is its route's place in ids.json, from 1.
    map.features = [{ id: 2, source: 'route-snapshot', properties: {} }]
    map.handlers.click?.({ point: { x: 1, y: 1 } } as never)
    await waitFor(() =>
      expect(apiClient.GET).toHaveBeenCalledWith('/api/v1/routes/{route_id}/geometry/', {
        params: { path: { route_id: secondRoute.id } },
      }),
    )
    map.handlers.mousemove?.({ point: { x: 1, y: 1 } } as never)
    await waitFor(() =>
      expect(map.filters['snapshot-hovered']).toEqual(['all', FIVE_KM, ['==', ['id'], 2]]),
    )
    expect(viewportCalls()).toHaveLength(0)
  })

  it('applies the filters to a newer snapshot on an open page', async () => {
    vi.stubGlobal('fetch', snapshotFetch())
    render(<App />)
    await waitFor(() => expect(MockMap.last?.filters['snapshot-routes']).toEqual(FIVE_KM))
    const newer = 'fedcba9876543210'
    vi.stubGlobal(
      'fetch',
      snapshotFetch({
        ok: true,
        body: {
          version: newer,
          tiles: `v/${newer}/routes.pmtiles`,
          ids: `v/${newer}/ids.json`,
          routes: 2,
        },
      }),
    )
    vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 11 * 60 * 1000)
    document.dispatchEvent(new Event('visibilitychange'))
    await waitFor(() =>
      expect(document.querySelector('.map-canvas')).toHaveAttribute('data-map-snapshot', newer),
    )
    await waitFor(() => expect(MockMap.last?.filters['snapshot-routes']).toEqual(FIVE_KM))
    expect(MockMap.last?.missingLayers).toEqual([])
  })

  it('filters distance and ascent itself, without the viewport API', async () => {
    vi.stubGlobal('fetch', snapshotFetch())
    window.history.replaceState({}, '', '/?dmin=0&emax=800')
    render(<App />)
    await waitFor(() =>
      expect(MockMap.last?.filters['snapshot-routes']).toEqual([
        'all',
        ['has', 'a'],
        ['<=', ['get', 'a'], 800],
      ]),
    )
    expect(viewportCalls()).toHaveLength(0)
  })

  it('asks the viewport API while a filter is set and hides the snapshot', async () => {
    vi.stubGlobal('fetch', snapshotFetch())
    const user = userEvent.setup()
    render(<App />)
    await waitFor(() => expect(MockMap.last?.layout['snapshot-routes']?.visibility).toBe('visible'))
    await user.type(screen.getByRole('searchbox', { name: /search routes/i }), 'ridge')
    await waitFor(() => expect(viewportCalls().length).toBeGreaterThan(0))
    for (const [, options] of viewportCalls())
      expect((options as { params: { query: Record<string, unknown> } }).params.query.search).toBe(
        'ridge',
      )
    expect(MockMap.last!.layout['snapshot-routes']?.visibility).toBe('none')
  })

  it('asks the API while the snapshot is slow and keeps its lines until the snapshot draws', async () => {
    MockMap.baseTilesHang = true
    let release = () => {}
    const fetchMock = snapshotFetch()
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string) =>
        url.endsWith('/snapshot/current.json')
          ? new Promise((resolve) => {
              release = () => resolve(fetchMock(url))
            })
          : fetchMock(url),
      ),
    )
    vi.mocked(apiClient.GET).mockImplementation(((path: string) =>
      Promise.resolve({
        data: path.includes('/viewport/')
          ? {
              mode: 'routes',
              zoom: 7,
              data_zoom: 7,
              cells: [],
              routes: [{ ...route, geometry }],
              truncated: false,
            }
          : { count: 2, next: null, previous: null, results: [route, secondRoute] },
        error: undefined,
      })) as never)
    render(<App />)
    await waitFor(() => expect(viewportCalls().length).toBeGreaterThan(0), { timeout: 3000 })
    const lines = MockMap.last!.sources['browse-routes']!.setData
    await waitFor(() =>
      expect(lines).toHaveBeenLastCalledWith(
        expect.objectContaining({ features: [expect.anything()] }),
      ),
    )
    release()
    await waitFor(() => expect(MockMap.last?.layout['snapshot-routes']?.visibility).toBe('visible'))
    // Cleared once the snapshot's tiles are in, though the base map's never come.
    await waitFor(() =>
      expect(lines).toHaveBeenLastCalledWith(expect.objectContaining({ features: [] })),
    )
  })

  it('goes back to the viewport API when the snapshot tiles fail', async () => {
    vi.stubGlobal('fetch', snapshotFetch())
    render(<App />)
    await waitFor(() => expect(MockMap.last?.sources['route-snapshot']).toBeDefined())
    expect(viewportCalls()).toHaveLength(0)
    MockMap.last!.handlers.error?.({ sourceId: 'route-snapshot', error: new Error('416') } as never)
    await waitFor(() => expect(viewportCalls().length).toBeGreaterThan(0))
    expect(MockMap.last!.sources['route-snapshot']).toBeUndefined()
    expect(screen.queryByText(/map tiles/i)).not.toBeInTheDocument()
  })

  it.each([
    ['is missing', { ok: false }],
    [
      'names a file outside its version',
      { ok: true, body: { version: VERSION, tiles: '../x', ids: 'y' } },
    ],
    ['has a bad version', { ok: true, body: { version: '../../etc', tiles: 'a', ids: 'b' } }],
  ])('uses the viewport API when the pointer %s', async (_, pointer) => {
    vi.stubGlobal('fetch', snapshotFetch(pointer))
    render(<App />)
    await waitFor(() => expect(viewportCalls().length).toBeGreaterThan(0))
    expect(MockMap.last?.sources['route-snapshot']).toBeUndefined()
  })
})
