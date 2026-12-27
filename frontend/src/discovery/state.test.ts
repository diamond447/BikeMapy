import { beforeEach, describe, expect, it } from 'vitest'
import { INITIAL_FILTERS, STORAGE_KEY, parseState, writeUrl } from './state'

describe('discovery URL state', () => {
  beforeEach(() => {
    localStorage.clear()
    window.history.replaceState({}, '', '/')
  })

  it('hydrates filters, viewport, and selected route from a shared URL', () => {
    window.history.replaceState(
      {},
      '',
      '/?q=forest&author=Jana&lng=17.1&lat=49.3&z=11&route=route-1',
    )
    const state = parseState()
    expect(state.filters.search).toBe('forest')
    expect(state.filters.author).toBe('Jana')
    expect(state.view.zoom).toBe(11)
    expect(state.routeId).toBe('route-1')
  })

  it('uses defaults for missing URL values and restores private state only without URL state', () => {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        filters: { search: 'private', author: 'Jana', max_distance_m: '60000' },
        view: { longitude: 1 },
      }),
    )
    window.history.replaceState({}, '', '/?q=shared')
    const shared = parseState()
    expect(shared.filters.search).toBe('shared')
    expect(shared.routeId).toBeNull()
    expect(shared.view).toEqual(
      expect.objectContaining({ longitude: 16.6, latitude: 49.2, zoom: 7.5 }),
    )
    window.history.replaceState({}, '', '/')
    const restored = parseState()
    // Ranges come back; an old text search does not, and a route opens only from a link.
    expect(restored.filters.max_distance_m).toBe('60000')
    expect(restored.filters.search).toBe('')
    expect(restored.filters.author).toBe('')
    expect(restored.routeId).toBeNull()
  })

  it('starts at 5 km and only in map view, and remembers either being turned off', () => {
    window.history.replaceState({}, '', '/?lng=16.6&lat=49.2&z=8')
    expect(parseState().filters.min_distance_m).toBe('5000')
    expect(parseState().viewportOnly).toBe(true)
    window.history.replaceState({}, '', '/?lng=16.6&lat=49.2&z=8&dmin=0&inview=0')
    expect(parseState().filters.min_distance_m).toBe('')
    expect(parseState().viewportOnly).toBe(false)

    writeUrl(INITIAL_FILTERS, { longitude: 16.6, latitude: 49.2, zoom: 8 }, null, 'replace', true)
    expect(window.location.search).not.toContain('dmin')
    expect(window.location.search).not.toContain('inview')
    writeUrl(
      { ...INITIAL_FILTERS, min_distance_m: '' },
      { longitude: 16.6, latitude: 49.2, zoom: 8 },
      null,
      'replace',
      false,
    )
    expect(window.location.search).toContain('dmin=0')
    expect(window.location.search).toContain('inview=0')
  })

  it('writes canonical filter, viewport, and route parameters', () => {
    writeUrl(
      {
        search: 'forest',
        author: '',
        year: '',
        category: '',
        min_distance_m: '5000',
        max_distance_m: '',
        min_ascent_m: '',
        max_ascent_m: '',
      },
      { longitude: 16.6, latitude: 49.2, zoom: 7.5 },
      'route-1',
      'replace',
      false,
      'forest-loop',
    )
    expect(window.location.search).toContain('q=forest')
    expect(window.location.search).toContain('route=route-1')
    expect(window.location.search).toContain('slug=forest-loop')
    expect(window.location.search).toContain('inview=0')
  })

  it('keeps an open thread in the URL, with its title only in the history entry', () => {
    const view = { longitude: 16.6, latitude: 49.2, zoom: 8 }
    const thread = { id: 7, title: 'MTB Brnensko', url: 'https://f.test/7' }
    writeUrl(INITIAL_FILTERS, view, null, 'push', true, null, thread, 1)
    expect(window.location.search).toContain('thread=7')
    expect(parseState().thread).toEqual(thread)
    // The same link opened by someone else.
    window.history.replaceState({}, '', window.location.href)
    expect(parseState().thread).toEqual({ id: 7, title: '', url: '' })
    window.history.replaceState({}, '', '/?thread=seven')
    expect(parseState().thread).toBeNull()
  })
})
