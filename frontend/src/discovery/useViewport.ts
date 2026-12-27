import { useEffect, useMemo, useRef, useState } from 'react'

import type { ExpressionSpecification } from 'maplibre-gl'

import { apiClient } from '../api/client'
import type { Filters, ViewState, ViewportResponse } from './types'
import { snapshotFilter } from './routeSnapshot'
import { useDebouncedFilters } from './useDebouncedFilters'
import { isZoomedOutTooFar, snapToTileGrid } from './viewportGrid'

export type ViewportCopy = { mapUnavailable: string }

export function useViewport(
  view: ViewState,
  filters: Filters,
  ready: boolean,
  retryToken: number,
  copy: ViewportCopy,
  /** An open forum thread: the map shows only its routes. */
  thread: number | null = null,
  /** The route snapshot is loaded: it draws the map, without requests, where it can. */
  snapshotAvailable = false,
  /**
   * Route id to the snapshot's feature id, with the static catalogue: it names every
   * route a search or thread matches, so the snapshot draws those too.
   */
  featureIds: Map<string, number> | null = null,
) {
  const [state, setState] = useState<{
    data: ViewportResponse | null
    loading: boolean
    error: string | null
    /** The view is wider than the API serves; no request was sent. */
    zoomedOut: boolean
  }>({ data: null, loading: false, error: null, zoomedOut: false })
  const requestIdRef = useRef(0)
  const requestControllerRef = useRef<AbortController | null>(null)
  const mountedRef = useRef(true)
  const debouncedFilters = useDebouncedFilters(filters)
  // The same settled filters decide both, so no request for other filters slips out.
  const mapFilter = useMemo(
    () => (snapshotAvailable && thread === null ? snapshotFilter(debouncedFilters.filters) : null),
    [debouncedFilters.filters, snapshotAvailable, thread],
  )
  const snapshot = mapFilter !== null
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
    if (snapshot) {
      requestIdRef.current += 1
      requestControllerRef.current?.abort()
      requestControllerRef.current = null
      // The snapshot covers every zoom; nothing to load or refuse here.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setState({ data: null, loading: false, error: null, zoomedOut: false })
      return
    }
    if (!ready) return
    if (isZoomedOutTooFar(view.bounds)) {
      requestIdRef.current += 1
      requestControllerRef.current?.abort()
      requestControllerRef.current = null
      // The API would refuse this view; say so instead of failing a request.
      setState({ data: null, loading: false, error: null, zoomedOut: true })
      return
    }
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
    setState((current) => ({ ...current, loading: true, error: null, zoomedOut: false }))
    apiClient
      .GET('/api/v1/routes/viewport/', {
        params: { query } as never,
        signal: controller.signal,
      })
      .then(({ data, error }) => {
        if (!mountedRef.current || !active || requestIdRef.current !== requestId) return
        if (error || !data) throw new Error(copy.mapUnavailable)
        setState({ data, loading: false, error: null, zoomedOut: false })
      })
      .catch(() => {
        if (mountedRef.current && active && requestIdRef.current === requestId)
          setState((current) => ({
            ...current,
            loading: false,
            error: copy.mapUnavailable,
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
    snapshot,
    thread,
    view.bounds,
    view.latitude,
    view.longitude,
    view.zoom,
  ])
  const { data } = state
  const matchFilter = useMemo<ExpressionSpecification | null>(() => {
    if (snapshot || !featureIds || !data) return null
    const matches = data.routes.flatMap(({ id }) => featureIds.get(id) ?? [])
    return ['in', ['id'], ['literal', matches]]
  }, [data, featureIds, snapshot])
  /** snapshotFilter: the snapshot draws the map, filtered by this; null: the API does. */
  return {
    ...state,
    data: matchFilter ? null : data,
    snapshotFilter: mapFilter ?? matchFilter,
  }
}
