import { fetchWithTimeout } from '../api/timeout'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ExpressionSpecification } from 'maplibre-gl'

import { apiBaseUrl, staticCatalogueUrl } from '../api/client'
import type { Filters } from './types'

/**
 * The static route map the backend writes (backend/apps/catalogue/snapshot.py):
 * vector tiles of every public route line, where a feature's id is its route's
 * place in `ids`, counted from 1. The unfiltered map draws from it instead of
 * asking the viewport API at every pan.
 */
export type RouteSnapshot = {
  version: string
  /** Absolute URL of the PMTiles file. */
  tilesUrl: string
  ids: string[]
  /** Route id to feature id. */
  featureIds: Map<string, number>
}

export const SNAPSHOT_SOURCE = 'route-snapshot'
export const SNAPSHOT_LAYER = 'routes'

const VERSION = /^[0-9a-f]{16}$/
// The range filters the tiles carry: d is a route's distance, a its ascent (metres).
const RANGES: Partial<Record<keyof Filters, ['>=' | '<=', 'd' | 'a']>> = {
  min_distance_m: ['>=', 'd'],
  max_distance_m: ['<=', 'd'],
  min_ascent_m: ['>=', 'a'],
  max_ascent_m: ['<=', 'a'],
}
// Plain decimals only; the API answers anything else with an error the map should show.
const DECIMAL = /^\d+(\.\d+)?$/

/**
 * The map filter that matches the API's for these filters, or null when only the
 * API can apply them (search, author, year, category). Like the API, a range leaves
 * out a route whose distance or ascent is unknown.
 */
export function snapshotFilter(filters: Filters): ExpressionSpecification | null {
  const conditions: ExpressionSpecification[] = []
  for (const [name, value] of Object.entries(filters) as [keyof Filters, string][]) {
    if (!value) continue
    const range = RANGES[name]
    if (!range || !DECIMAL.test(value)) return null
    const [operator, property] = range
    conditions.push(['has', property], [operator, ['get', property], Number(value)])
  }
  return ['all', ...conditions]
}

export function snapshotEnabled(value: string | undefined = import.meta.env.VITE_ROUTE_SNAPSHOT) {
  return value?.trim().toLowerCase() !== 'false'
}

export function snapshotPointerUrl(
  base: string = apiBaseUrl,
  catalogue: string | null = staticCatalogueUrl,
) {
  // With the static catalogue the tiles lie next to it, and there is no API to ask.
  return catalogue
    ? new URL('snapshot/current.json', catalogue).toString()
    : new URL('/snapshot/current.json', base).toString()
}

/** A file of this version, refusing paths that leave the snapshot directory. */
function versionFile(pointer: string, version: string, path: unknown, name: string): string {
  if (path !== `v/${version}/${name}`) throw new Error('unexpected snapshot path')
  return new URL(path, pointer).toString()
}

/** The route id behind a rendered snapshot feature. */
export function snapshotRouteId(snapshot: RouteSnapshot, featureId: unknown): string | null {
  return typeof featureId === 'number' ? (snapshot.ids[featureId - 1] ?? null) : null
}

/** The current snapshot; `known` again when it is still the current version. */
export async function loadRouteSnapshot(
  signal?: AbortSignal,
  pointer: string = snapshotPointerUrl(),
  known: RouteSnapshot | null = null,
): Promise<RouteSnapshot> {
  const response = await fetchWithTimeout(pointer, { signal })
  if (!response.ok) throw new Error(`snapshot pointer: ${response.status}`)
  const current = (await response.json()) as Record<string, unknown>
  const version = current.version
  if (typeof version !== 'string' || !VERSION.test(version))
    throw new Error('unexpected snapshot version')
  if (known?.version === version) return known
  const tilesUrl = versionFile(pointer, version, current.tiles, 'routes.pmtiles')
  const idsResponse = await fetchWithTimeout(
    versionFile(pointer, version, current.ids, 'ids.json'),
    {
      signal,
    },
  )
  if (!idsResponse.ok) throw new Error(`snapshot ids: ${idsResponse.status}`)
  const ids = (await idsResponse.json()) as unknown
  if (!Array.isArray(ids) || !ids.every((id) => typeof id === 'string'))
    throw new Error('unexpected snapshot ids')
  if (typeof current.routes === 'number' && current.routes !== ids.length)
    throw new Error('snapshot ids do not match the pointer')
  return {
    version,
    tilesUrl,
    ids,
    featureIds: new Map(ids.map((id, index) => [id, index + 1])),
  }
}

export type RouteSnapshotState = {
  /** Null while loading, when switched off, or after it failed: the map uses the API. */
  snapshot: RouteSnapshot | null
  /**
   * The first load is over (or took too long): the map may ask the API now without
   * the request going to waste once the snapshot arrives.
   */
  settled: boolean
  /** The tiles failed to load; give up on the snapshot for this page. */
  fail: () => void
}

// How long the map waits for the snapshot before it asks the viewport API.
export const SNAPSHOT_SETTLE_MS = 1500
// How often an open page checks for a newer snapshot, so removed routes go away.
export const SNAPSHOT_REFRESH_MS = 10 * 60 * 1000

/**
 * Load the snapshot, then check now and then for a newer one; a failed first load
 * leaves the map on the viewport API. A failed later check keeps the one it has.
 */
export function useRouteSnapshot(enabled: boolean = snapshotEnabled()): RouteSnapshotState {
  const [snapshot, setSnapshot] = useState<RouteSnapshot | null>(null)
  const [failed, setFailed] = useState(false)
  const [waited, setWaited] = useState(false)
  const snapshotRef = useRef<RouteSnapshot | null>(null)
  useEffect(() => {
    if (!enabled || failed) return
    let controller = new AbortController()
    let checkedAt = 0
    const load = (first: boolean) => {
      controller.abort()
      const current = (controller = new AbortController())
      checkedAt = Date.now()
      loadRouteSnapshot(current.signal, undefined, snapshotRef.current).then(
        (next) => {
          snapshotRef.current = next
          setSnapshot(next)
        },
        () => {
          if (first && !current.signal.aborted) setFailed(true)
        },
      )
    }
    const refresh = () => {
      if (document.visibilityState !== 'hidden' && Date.now() - checkedAt >= SNAPSHOT_REFRESH_MS)
        load(false)
    }
    load(true)
    const settle = setTimeout(() => setWaited(true), SNAPSHOT_SETTLE_MS)
    const interval = setInterval(refresh, SNAPSHOT_REFRESH_MS)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      controller.abort()
      clearTimeout(settle)
      clearInterval(interval)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [enabled, failed])
  const fail = useCallback(() => setFailed(true), [])
  const active = enabled && !failed
  return {
    snapshot: active ? snapshot : null,
    settled: !active || snapshot !== null || waited,
    fail,
  }
}
