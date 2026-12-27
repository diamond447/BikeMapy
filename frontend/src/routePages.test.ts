import { afterEach, describe, expect, it } from 'vitest'

import type { components } from './api/generated/schema'
import { parseState, writeUrl } from './discovery/state'
import { routeIdFromPath, renderRoutePage, routePagePath, routePageUrl } from './routePages'

const SITE = 'https://rides.example.test'
const SHELL = `<!doctype html>
<html lang="en">
  <head>
    <meta name="description" content="Old" />
    <meta property="og:title" content="Old" />
    <title>Old</title>
    <link rel="canonical" href="https://rides.example.test/" />
  </head>
  <body><div id="root"></div></body>
</html>`

const id = '00000000-0000-4000-8000-000000000001'

function route(thread: string): components['schemas']['Route'] {
  const post = {
    url: 'https://forum.example.test/?p=1&n=1',
    thread_title: thread,
    thread_url: 'https://forum.example.test/t',
    author: 'A <b>',
    posted_at: '2024-05-01T10:00:00Z',
  }
  return {
    id,
    title: `${thread} — A`,
    distance_m: '12345.6',
    ascent_m: '400.4',
    sources: [{ posts: [post] }],
  } as unknown as components['schemas']['Route']
}

describe('route pages', () => {
  afterEach(() => window.history.replaceState(null, '', '/'))

  it('names the page after the thread and reads the route back from its path', () => {
    expect(routePagePath(id, 'Šumava: Žďár & okolí')).toBe(`/trasa/sumava-zdar-okoli/${id}`)
    expect(routePagePath(id, '???')).toBe(`/trasa/trasa/${id}`)
    expect(routeIdFromPath(`/trasa/sumava/${id}`)).toBe(id)
    expect(routeIdFromPath('/')).toBeNull()
    expect(routeIdFromPath('/trasa/sumava/x')).toBeNull()
  })

  it('writes the words of a route into the shell', () => {
    const url = routePageUrl(SITE, route('Okruh $& <i>'))
    expect(url).toBe(`${SITE}/trasa/okruh-i/${id}`)
    const html = renderRoutePage(SHELL, route('Okruh $& <i>'), SITE)
    const page = new DOMParser().parseFromString(html, 'text/html')
    expect(page.documentElement.lang).toBe('cs')
    expect(page.querySelectorAll('title')).toHaveLength(1)
    expect(page.title).toMatch(/^Okruh \$& <i>, 12,3 km · BikeMapy$/)
    expect(page.querySelectorAll('meta[name=description]')).toHaveLength(1)
    expect(page.querySelectorAll('link[rel=canonical]')).toHaveLength(1)
    expect(page.querySelector('link[rel=canonical]')?.getAttribute('href')).toBe(url)
    expect(page.querySelector('#root h1')?.textContent).toBe('Okruh $& <i>')
    expect(page.querySelector('#root i, #root b')).toBeNull()
  })

  it('opens the route of its page, then moves to the address of the app', () => {
    window.history.replaceState(null, '', `/trasa/okruh/${id}`)
    const state = parseState()
    expect(state.routeId).toBe(id)
    writeUrl(state.filters, state.view, id, 'replace')
    expect(window.location.pathname).toBe('/')
    expect(new URLSearchParams(window.location.search).get('route')).toBe(id)
  })
})
