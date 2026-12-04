import { useEffect, useMemo, useRef, useState } from 'react'

import type { components } from '../api/generated/schema'
import type { Filters, ViewState } from './types'
import { fetchThreadGroups } from './threadsApi'
import { useDebouncedFilters } from './useDebouncedFilters'
import { snapPoint, snapToTileGrid } from './viewportGrid'

export type ThreadGroup = components['schemas']['RouteThreadGroup']

export type ThreadGroupsState = {
  groups: ThreadGroup[]
  /** Groups across all pages; only the first page (up to 100) is loaded. */
  groupCount: number
  routeCount: number
  loading: boolean
  error: string | null
}

const PAGE_SIZE = 100

/**
 * Routes grouped by the forum thread they were posted in, nearest to the map centre
 * first. With "only in map view" it waits for the map's bounds, as the route list does.
 */
export function useThreadGroups(
  filters: Filters,
  view: ViewState,
  viewportOnly: boolean,
  retryToken: number,
  copy: { unavailable: string },
  enabled = true,
): ThreadGroupsState {
  const [state, setState] = useState<ThreadGroupsState>({
    groups: [],
    groupCount: 0,
    routeCount: 0,
    loading: true,
    error: null,
  })
  const debouncedFilters = useDebouncedFilters(filters)
  const controllerRef = useRef<AbortController | null>(null)
  const query = useMemo(() => {
    const params = new URLSearchParams({ page_size: String(PAGE_SIZE) })
    Object.entries(debouncedFilters.filters).forEach(([key, value]) => {
      if (value) params.set(key, value)
    })
    params.set('near', snapPoint(view.longitude, view.latitude, view.zoom))
    if (viewportOnly && view.bounds) {
      // Snapped like the map layer, so nearby views ask the same (cacheable) URL.
      const [west, south, east, north] = snapToTileGrid(view.bounds, view.zoom)
      params.set('west', String(west))
      params.set('south', String(south))
      params.set('east', String(east))
      params.set('north', String(north))
    }
    return params.toString()
  }, [
    debouncedFilters.filters,
    view.bounds,
    view.latitude,
    view.longitude,
    view.zoom,
    viewportOnly,
  ])
  const waiting = !enabled || (viewportOnly && !view.bounds)

  useEffect(() => {
    if (waiting) return
    const controller = new AbortController()
    controllerRef.current?.abort()
    controllerRef.current = controller
    // Show the request as pending while it is in flight.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setState((current) => ({ ...current, loading: true, error: null }))
    fetchThreadGroups(Object.fromEntries(new URLSearchParams(query)), controller.signal)
      .then(({ data, error }) => {
        if (controller.signal.aborted) return
        if (error || !data) throw new Error(copy.unavailable)
        setState({
          groups: data.results,
          groupCount: data.count,
          routeCount: data.route_count,
          loading: false,
          error: null,
        })
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        setState((current) => ({
          ...current,
          loading: false,
          error: error instanceof Error ? error.message : copy.unavailable,
        }))
      })
    return () => controller.abort()
  }, [copy.unavailable, debouncedFilters.revision, query, retryToken, waiting])

  return state
}
