import { useEffect, useRef, useState } from 'react'

import { apiClient } from '../api/client'
import type { Filters, ViewState, ViewportResponse } from './types'
import { useDebouncedFilters } from './useDebouncedFilters'
import { snapToTileGrid } from './viewportGrid'

export type ViewportCopy = { mapUnavailable: string }

export function useViewport(
  view: ViewState,
  filters: Filters,
  ready: boolean,
  retryToken: number,
  copy: ViewportCopy,
  /** An open forum thread: the map shows only its routes. */
  thread: number | null = null,
) {
  const [state, setState] = useState<{
    data: ViewportResponse | null
    loading: boolean
    error: string | null
  }>({ data: null, loading: false, error: null })
  const requestIdRef = useRef(0)
  const requestControllerRef = useRef<AbortController | null>(null)
  const mountedRef = useRef(true)
  const debouncedFilters = useDebouncedFilters(filters)
  const previousFiltersRef = useRef(filters)
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      requestControllerRef.current?.abort()
      requestControllerRef.current = null
      requestIdRef.current += 1
    }
  }, [])
  useEffect(() => {
    if (previousFiltersRef.current === filters) return
    previousFiltersRef.current = filters
    requestIdRef.current += 1
    requestControllerRef.current?.abort()
    requestControllerRef.current = null
  }, [filters])
  useEffect(() => {
    if (!ready) return
    const requestId = ++requestIdRef.current
    const controller = new AbortController()
    requestControllerRef.current?.abort()
    requestControllerRef.current = controller
    let active = true
    const span = Math.max(0.05, 35 / 2 ** view.zoom)
    const [west, south, east, north] = snapToTileGrid(
      view.bounds ?? [
        view.longitude - span * 1.4,
        view.latitude - span,
        view.longitude + span * 1.4,
        view.latitude + span,
      ],
      view.zoom,
    )
    const query = {
      west,
      south,
      east,
      north,
      zoom: Math.round(view.zoom),
      limit: 2000,
      cell_limit: 10000,
      ...Object.fromEntries(Object.entries(debouncedFilters.filters).filter(([, value]) => value)),
      ...(thread !== null ? { thread } : {}),
    }
    // Mark the external request as pending while it is in flight.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setState((current) => ({ ...current, loading: true, error: null }))
    apiClient
      .GET('/api/v1/routes/viewport/', {
        params: { query } as never,
        signal: controller.signal,
      })
      .then(({ data, error }) => {
        if (!mountedRef.current || !active || requestIdRef.current !== requestId) return
        if (error || !data) throw new Error(copy.mapUnavailable)
        setState({ data, loading: false, error: null })
      })
      .catch((error: unknown) => {
        if (mountedRef.current && active && requestIdRef.current === requestId)
          setState((current) => ({
            ...current,
            loading: false,
            error: error instanceof Error ? error.message : copy.mapUnavailable,
          }))
      })
      .finally(() => {
        if (requestControllerRef.current === controller) requestControllerRef.current = null
      })
    return () => {
      active = false
      controller.abort()
      if (requestControllerRef.current === controller) requestControllerRef.current = null
    }
  }, [
    copy.mapUnavailable,
    debouncedFilters.filters,
    debouncedFilters.revision,
    ready,
    retryToken,
    thread,
    view.bounds,
    view.latitude,
    view.longitude,
    view.zoom,
  ])
  return state
}
