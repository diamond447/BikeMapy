import { DEFAULT_VIEW } from '../mapProvider'
import { routeIdFromPath } from '../routePages'
import type { DiscoveryState, Filters, OpenThread, ViewState } from './types'

export const DEFAULT_FILTERS: Filters = {
  search: '',
  author: '',
  year: '',
  category: '',
  min_distance_m: '',
  max_distance_m: '',
  min_ascent_m: '',
  max_ascent_m: '',
}
/** What a first visit shows: routes of at least 5 km. Clearing it is remembered in the URL. */
export const INITIAL_FILTERS: Filters = { ...DEFAULT_FILTERS, min_distance_m: '5000' }
// v2: the 5 km default and "only in map view" would not reach visitors with an older save.
export const STORAGE_KEY = 'bikemapy:discovery-state:v2'

export function filtersChanged(filters: Filters): boolean {
  return (Object.keys(INITIAL_FILTERS) as (keyof Filters)[]).some(
    (key) => filters[key] !== INITIAL_FILTERS[key],
  )
}

export function categoriesEnabled(): boolean {
  return import.meta.env.VITE_ENABLE_CATEGORIES === 'true'
}

export function normalizeFilters(filters: Filters): Filters {
  return categoriesEnabled() ? filters : { ...filters, category: '' }
}

/** The open thread: its id is in the URL, its title only in this visitor's history entry. */
function parseThread(id: string | null): OpenThread | null {
  if (!id || !/^\d{1,9}$/.test(id)) return null
  const known = (window.history.state as Partial<DiscoveryState> | null)?.thread
  return known?.id === Number(id) ? known : { id: Number(id), title: '', url: '' }
}

export function parseState(): DiscoveryState {
  let saved: Partial<DiscoveryState> = {}
  try {
    saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}') as typeof saved
  } catch {
    /* malformed preference */
  }
  const params = new URLSearchParams(window.location.search)
  const pageRouteId = routeIdFromPath(window.location.pathname)
  const hasExplicitUrlState = params.toString().length > 0 || pageRouteId !== null
  const number = (key: string, fallback: number) => {
    const raw = params.get(key)
    if (raw === null || raw.trim() === '') return fallback
    const value = Number(raw)
    return Number.isFinite(value) ? value : fallback
  }
  const aliases: Record<keyof Filters, string> = {
    search: 'q',
    author: 'author',
    year: 'year',
    category: 'category',
    min_distance_m: 'dmin',
    max_distance_m: 'dmax',
    min_ascent_m: 'emin',
    max_ascent_m: 'emax',
  }
  const hasUrlBounds = ['w', 's', 'e', 'n'].every((key) => params.has(key))
  const bounds = hasUrlBounds
    ? ([number('w', -180), number('s', -85), number('e', 180), number('n', 85)] as [
        number,
        number,
        number,
        number,
      ])
    : undefined
  return {
    filters: (Object.keys(DEFAULT_FILTERS) as (keyof Filters)[]).reduce(
      (result, key) => ({
        ...result,
        // "0" in the URL is a filter the visitor cleared on purpose.
        [key]: (() => {
          const raw = params.get(aliases[key])
          if (raw !== null) return raw === '0' && INITIAL_FILTERS[key] ? '' : raw
          return hasExplicitUrlState
            ? INITIAL_FILTERS[key]
            : // Last week's text search would greet the visitor with an empty list.
              ((key === 'search' || key === 'author' ? null : saved.filters?.[key]) ??
                INITIAL_FILTERS[key])
        })(),
      }),
      { ...DEFAULT_FILTERS },
    ),
    view: {
      longitude: number('lng', DEFAULT_VIEW.longitude),
      latitude: number('lat', DEFAULT_VIEW.latitude),
      zoom: number('z', DEFAULT_VIEW.zoom),
      bounds,
    },
    // A route opens only from a link: coming back to the site starts at the map.
    routeId: params.get('route') ?? pageRouteId,
    thread: parseThread(params.get('thread')),
    viewportOnly:
      params.get('inview') === '1' ||
      (params.get('inview') !== '0' && (hasExplicitUrlState || saved.viewportOnly !== false)),
  }
}

/** Set for a route or a thread opened from a list on this page: closing it goes back there. */
export const stepsToResults = () => (window.history.state as { steps?: number } | null)?.steps ?? 0

export function writeUrl(
  filters: Filters,
  view: ViewState,
  routeId: string | null,
  mode: 'push' | 'replace',
  viewportOnly = true,
  routeSlug?: string | null,
  thread: OpenThread | null = null,
  /** How many entries back the list is that this one was opened from; 0 for none. */
  steps = 0,
) {
  const params = new URLSearchParams()
  const aliases: Record<keyof Filters, string> = {
    search: 'q',
    author: 'author',
    year: 'year',
    category: 'category',
    min_distance_m: 'dmin',
    max_distance_m: 'dmax',
    min_ascent_m: 'emin',
    max_ascent_m: 'emax',
  }
  ;(Object.keys(aliases) as (keyof Filters)[]).forEach((key) => {
    // Defaults stay out of the URL; a cleared default is written as "0".
    if (filters[key] !== INITIAL_FILTERS[key]) params.set(aliases[key], filters[key] || '0')
  })
  params.set('lng', view.longitude.toFixed(4))
  params.set('lat', view.latitude.toFixed(4))
  params.set('z', view.zoom.toFixed(2))
  if (view.bounds) {
    params.set('w', view.bounds[0].toFixed(4))
    params.set('s', view.bounds[1].toFixed(4))
    params.set('e', view.bounds[2].toFixed(4))
    params.set('n', view.bounds[3].toFixed(4))
  }
  if (thread) params.set('thread', String(thread.id))
  if (routeId) params.set('route', routeId)
  if (routeId && routeSlug) params.set('slug', routeSlug)
  if (!viewportOnly) params.set('inview', '0')
  const query = params.toString()
  // A route's own page turns into the app's address, which can also close the route.
  const path = routeIdFromPath(window.location.pathname) ? '/' : window.location.pathname
  const url = `${path}${query ? `?${query}` : ''}`
  window.history[mode === 'push' ? 'pushState' : 'replaceState'](
    { filters, view, routeId, thread, steps: mode === 'push' ? steps : stepsToResults() },
    '',
    url,
  )
}
