import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  fetchPublicRoute,
  withAbortDeadline,
  isRouteId,
  renderRouteDocument,
  routeApiUrl,
} from '../functions/metadata'
import { onRequest as onRouteRequest } from '../functions/index'
import { onRequestGet as onRoutePage } from '../functions/trasa/[name]/[id]'
import { onRequest as onSitemapRequest } from '../functions/sitemap.xml'

const routeId = '123e4567-e89b-12d3-a456-426614174000'

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('Pages metadata functions', () => {
  it('only accepts UUID route identifiers', () => {
    expect(isRouteId(routeId)).toBe(true)
    expect(isRouteId('not-a-route')).toBe(false)
    expect(isRouteId(null)).toBe(false)
  })

  it('fetches and validates a published route payload', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ id: routeId, slug: 'south-ridge', title: 'South Ridge' }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      }),
    )
    await expect(fetchPublicRoute(fetcher, 'https://api.example.test', routeId)).resolves.toEqual({
      id: routeId,
      slug: 'south-ridge',
      title: 'South Ridge',
    })
    expect(fetcher).toHaveBeenCalledWith(
      routeApiUrl('https://api.example.test', routeId),
      expect.objectContaining({
        headers: { Accept: 'application/json' },
        signal: expect.any(AbortSignal),
      }),
    )
  })

  it('renders escaped route metadata without retaining generic tags', () => {
    const html = renderRouteDocument(
      '<html><head><title>BikeMapy</title><meta name="description" content="generic" /><meta property="og:title" content="generic" /></head><body></body></html>',
      { id: routeId, slug: 'south-ridge', title: 'South <Ridge>' },
      'https://rides.example.test',
    )
    expect(html).toContain('<title>South &lt;Ridge&gt; · BikeMapy</title>')
    expect(html).not.toContain('og:image')
    expect(html).toContain('name="twitter:card" content="summary"')
    expect(html).toContain('rel="canonical" href="https://rides.example.test/?route=')
    expect(html).not.toContain('content="generic"')
  })

  it('describes a shared route by its length and climb', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          id: routeId,
          slug: 'south-ridge',
          title: 'South Ridge',
          distance_m: '48536.07',
          ascent_m: null,
        }),
      ),
    )
    const route = await fetchPublicRoute(fetcher, 'https://api.example.test', routeId)
    if (route === 'gone') throw new Error('route expected')
    const describe = (ascentM?: number) =>
      renderRouteDocument('<head></head>', { ...route!, ascentM }, 'https://rides.example.test')
        .match(/og:description" content="([^"]*)"/)?.[1]
        .replace(/\s/g, ' ')
    expect(describe()).toMatch(/^48,5 km · Trasa na kole/)
    expect(describe(1667.9)).toMatch(/^48,5 km · stoupání 1 668 m · Trasa/)
  })

  it('does not expand replacement patterns from route titles', () => {
    const html = renderRouteDocument(
      '<html><head><title>BikeMapy</title></head><body><script src="/app.js"></script></body></html>',
      { id: routeId, slug: 'south-ridge', title: "Ridge $' $` $& $$" },
      'https://rides.example.test',
    )
    expect(html).toContain('<title>Ridge $&#39; $` $&amp; $$ · BikeMapy</title>')
    expect(html.match(/<script/g)).toHaveLength(1)
    expect(html.match(/<body>/g)).toHaveLength(1)
  })

  it('serves route metadata through the Pages request handler', async () => {
    const next = vi
      .fn()
      .mockResolvedValue(
        new Response(
          '<html><head><title>BikeMapy</title><meta name="description" content="generic" /></head><body>app</body></html>',
          { headers: { 'content-type': 'text/html' } },
        ),
      )
    vi.stubGlobal(
      'fetch',
      vi
        .fn<typeof fetch>()
        .mockResolvedValue(
          new Response(JSON.stringify({ id: routeId, slug: 'south-ridge', title: 'South Ridge' })),
        ),
    )
    const response = await onRouteRequest({
      request: new Request(`https://rides.example.test/?route=${routeId}`),
      env: { PUBLIC_API_ORIGIN: 'https://api.example.test' },
      next,
    })
    expect(await response.text()).toContain('<title>South Ridge · BikeMapy</title>')
    expect(next).toHaveBeenCalledOnce()
  })

  it('requests the shell while the route metadata is still loading', async () => {
    let resolveFetch: (response: Response) => void = () => undefined
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>(
        () =>
          new Promise<Response>((resolve) => {
            resolveFetch = resolve
          }),
      ),
    )
    const next = vi
      .fn()
      .mockResolvedValue(new Response('<html><head><title>BikeMapy</title></head></html>'))
    const pending = onRouteRequest({
      request: new Request(`https://rides.example.test/?route=${routeId}`),
      env: { PUBLIC_API_ORIGIN: 'https://api.example.test' },
      next,
    })
    await vi.waitFor(() => expect(next).toHaveBeenCalledOnce())
    resolveFetch(new Response(JSON.stringify({ id: routeId, slug: 'south-ridge', title: 'Ridge' })))
    expect(await (await pending).text()).toContain('<title>Ridge · BikeMapy</title>')
    expect(next).toHaveBeenCalledOnce()
  })

  it('serves the shell once when the metadata request fails', async () => {
    const fallbackBody = '<html><head><title>BikeMapy</title></head></html>'
    const next = vi.fn().mockResolvedValue(new Response(fallbackBody))
    vi.stubGlobal('fetch', vi.fn<typeof fetch>().mockRejectedValue(new TypeError('offline')))
    const response = await onRouteRequest({
      request: new Request(`https://rides.example.test/?route=${routeId}`),
      env: { PUBLIC_API_ORIGIN: 'https://api.example.test' },
      next,
    })
    expect(await response.text()).toBe(fallbackBody)
    expect(next).toHaveBeenCalledOnce()
  })

  it('does not advertise a route that the public API does not return', async () => {
    const fallbackBody = '<html><head><title>BikeMapy</title></head></html>'
    const next = vi.fn().mockResolvedValue(new Response(fallbackBody))
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>().mockResolvedValue(new Response('{}', { status: 404 })),
    )
    const response = await onRouteRequest({
      request: new Request(`https://rides.example.test/?route=${routeId}`),
      env: { PUBLIC_API_ORIGIN: 'https://api.example.test' },
      next,
    })
    expect(response.status).toBe(404)
    expect(await response.text()).toBe(fallbackBody)
  })

  it('aborts an API request after its deadline', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn<typeof fetch>(
      (_input, init) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () =>
            reject(new DOMException('Aborted', 'AbortError')),
          )
        }),
    )
    const pending = withAbortDeadline(
      (signal) => fetcher('https://api.example.test/slow', { signal }),
      25,
    )
    const rejection = expect(pending).rejects.toMatchObject({ name: 'AbortError' })
    await vi.advanceTimersByTimeAsync(25)
    await rejection
    expect(fetcher.mock.calls[0]?.[1]?.signal?.aborted).toBe(true)
  })

  it('aborts a route whose response body stalls after headers', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (_input, init) => {
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          init?.signal?.addEventListener('abort', () =>
            controller.error(new DOMException('Aborted', 'AbortError')),
          )
        },
      })
      return new Response(body, { headers: { 'content-type': 'application/json' } })
    })
    const pending = fetchPublicRoute(fetcher, 'https://api.example.test', routeId, 25)
    const rejection = expect(pending).rejects.toMatchObject({ name: 'AbortError' })
    await vi.advanceTimersByTimeAsync(25)
    await rejection
    expect(fetcher.mock.calls[0]?.[1]?.signal?.aborted).toBe(true)
  })

  it('paginates the public sitemap and filters malformed route entries', async () => {
    const firstPage = Array.from({ length: 100 }, (_, index) => ({
      id: `route-${index}`,
      slug: `public-${index}`,
    }))
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const page = new URL(String(input)).searchParams.get('page')
      return new Response(
        JSON.stringify(
          page === '1'
            ? { count: 104, results: firstPage }
            : {
                results: [
                  { id: 'route-final', slug: 'final-route' },
                  { id: 'route-missing-slug' },
                  { slug: 'route-missing-id' },
                  null,
                ],
              },
        ),
      )
    })
    vi.stubGlobal('fetch', fetcher)
    const next = vi.fn()
    const response = await onSitemapRequest({
      request: new Request('https://rides.example.test/sitemap.xml'),
      env: { PUBLIC_API_ORIGIN: 'https://api.example.test' },
      next,
    })
    const body = await response.text()
    expect(response.headers.get('content-type')).toContain('application/xml')
    expect(body.match(/<url>/g)).toHaveLength(102)
    expect(body).toContain('route=route-final')
    expect(body).not.toContain('route-missing-slug')
    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(next).not.toHaveBeenCalled()
  })

  it('lists the whole catalogue while the API cache is cold', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const page = Number(new URL(String(input)).searchParams.get('page'))
      await new Promise((resolve) => setTimeout(resolve, 550))
      init?.signal?.throwIfAborted()
      const results = Array.from({ length: page === 19 ? 93 : 100 }, (_, index) => ({
        id: `route-${page}-${index}`,
        slug: 'public',
      }))
      return new Response(JSON.stringify({ count: 1893, results }))
    })
    vi.stubGlobal('fetch', fetcher)
    const next = vi.fn()
    const pending = onSitemapRequest({
      request: new Request('https://rides.example.test/sitemap.xml'),
      env: { PUBLIC_API_ORIGIN: 'https://api.example.test' },
      next,
    })
    await vi.runAllTimersAsync()
    expect((await (await pending).text()).match(/<url>/g)).toHaveLength(1894)
    expect(fetcher).toHaveBeenCalledTimes(19)
    expect(next).not.toHaveBeenCalled()
  })

  describe('with the static catalogue', () => {
    const page = 'r/' + routeId
    const file = (title: string) => ({
      route: { id: routeId, title, distance_m: '12345', sources: [] },
    })
    const files: Record<string, unknown> = {
      [`${page}.old.json`]: file('Old'),
      [`${page}.new.json`]: file('Okruh <b>'),
      'pages.json': [[routeId, 'Okruh Šumava']],
    }
    const env = {
      PUBLIC_API_ORIGIN: 'https://api.example.test',
      PUBLIC_SITE_URL: 'https://rides.example.test',
      VITE_STATIC_CATALOGUE_URL: 'https://files.example.test/',
      CATALOGUE: {
        list: ({ prefix }: { prefix: string }) =>
          Promise.resolve({
            objects: Object.keys(files)
              .filter((key) => key.startsWith(prefix))
              .map((key) => ({ key, uploaded: new Date(key.includes('new') ? 2 : 1) })),
          }),
        get: (key: string) =>
          Promise.resolve(key in files ? { json: () => Promise.resolve(files[key]) } : null),
      },
    }
    // As on Pages: only / has a file, any other address gets 404.html.
    const next = (input?: Request | string) =>
      Promise.resolve(
        input === 'https://rides.example.test/'
          ? new Response('<html><head></head><div id="root"></div></html>')
          : new Response('404.html', { status: 404 }),
      )
    const open = (id: string, overrides = {}) =>
      onRoutePage({
        request: new Request(`https://rides.example.test/trasa/x/${id}`),
        env: { ...env, ...overrides },
        params: { name: 'x', id },
        next,
      })

    it('makes the page of a route from its newest file, on both of its addresses', async () => {
      const fetcher = vi.fn<typeof fetch>()
      vi.stubGlobal('fetch', fetcher)
      const shared = await onRouteRequest({
        request: new Request(`https://rides.example.test/?route=${routeId}`),
        env,
        next,
      })
      for (const response of [await open(routeId), shared]) {
        expect(response.status).toBe(200)
        const html = await response.text()
        expect(html).toContain('<h1>Okruh &lt;b&gt;</h1>')
        expect(html).toContain(`href="https://rides.example.test/trasa/okruh-b/${routeId}"`)
      }
      expect(fetcher).not.toHaveBeenCalled()
    })

    it('answers 404 with the app for a route that is not published', async () => {
      const response = await open('123e4567-e89b-12d3-a456-426614174999')
      expect(response.status).toBe(404)
      expect(await response.text()).toContain('id="root"')
    })

    it('leaves the page to the app when the bucket fails', async () => {
      const list = () => Promise.reject(new Error('R2 is down'))
      const response = await open(routeId, { CATALOGUE: { ...env.CATALOGUE, list } })
      expect(response.status).toBe(200)
    })

    it('lists every route page in the sitemap', async () => {
      const response = await onSitemapRequest({
        request: new Request('https://rides.example.test/sitemap.xml'),
        env,
        next,
      })
      expect(await response.text()).toContain(
        `<loc>https://rides.example.test/trasa/okruh-sumava/${routeId}</loc>`,
      )
    })
  })

  it('falls back to the static sitemap when the API fails', async () => {
    const fallbackBody = '<urlset><url><loc>https://rides.example.test/</loc></url></urlset>'
    const next = vi.fn().mockResolvedValue(new Response(fallbackBody))
    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>().mockResolvedValue(new Response('offline', { status: 503 })),
    )
    const response = await onSitemapRequest({
      request: new Request('https://rides.example.test/sitemap.xml'),
      env: { PUBLIC_API_ORIGIN: 'https://api.example.test' },
      next,
    })
    expect(await response.text()).toBe(fallbackBody)
    expect(next).toHaveBeenCalledOnce()
  })

  it('falls back instead of serving a truncated sitemap over the route limit', async () => {
    const fallbackBody = '<urlset><url><loc>https://rides.example.test/</loc></url></urlset>'
    const next = vi.fn().mockResolvedValue(new Response(fallbackBody))
    const fullPage = Array.from({ length: 100 }, (_, index) => ({
      id: `route-${index}`,
      slug: `public-${index}`,
    }))
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async () => {
      return new Response(JSON.stringify({ count: 4501, results: fullPage }))
    })
    vi.stubGlobal('fetch', fetcher)
    const response = await onSitemapRequest({
      request: new Request('https://rides.example.test/sitemap.xml'),
      env: { PUBLIC_API_ORIGIN: 'https://api.example.test' },
      next,
    })
    expect(await response.text()).toBe(fallbackBody)
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(next).toHaveBeenCalledOnce()
  })

  it('passes non-GET sitemap requests through to Pages', async () => {
    const next = vi.fn().mockResolvedValue(new Response('fallback'))
    const fetcher = vi.fn<typeof fetch>()
    vi.stubGlobal('fetch', fetcher)
    const response = await onSitemapRequest({
      request: new Request('https://rides.example.test/sitemap.xml', { method: 'POST' }),
      env: { PUBLIC_API_ORIGIN: 'https://api.example.test' },
      next,
    })
    expect(await response.text()).toBe('fallback')
    expect(next).toHaveBeenCalledOnce()
    expect(fetcher).not.toHaveBeenCalled()
  })
})
