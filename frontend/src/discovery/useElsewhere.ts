import { useEffect, useMemo, useState } from 'react'

import type { Filters, ViewState } from './types'
import { fetchThreadGroups } from './threadsApi'
import { useDebouncedFilters } from './useDebouncedFilters'
import { snapPoint } from './viewportGrid'

type Bounds = [number, number, number, number]
export type Elsewhere = { routeCount: number; bounds: Bounds }

/**
 * What the same filters match outside the map view, and the box to show it in.
 * Asked only while the view itself holds nothing (`enabled`).
 */
export function useElsewhere(
  filters: Filters,
  view: ViewState,
  enabled: boolean,
): Elsewhere | null {
  const [answer, setAnswer] = useState<{ query: string; found: Elsewhere | null } | null>(null)
  const { filters: settled } = useDebouncedFilters(filters)
  const query = useMemo(() => {
    const params = new URLSearchParams({ page_size: '100' })
    Object.entries(settled).forEach(([key, value]) => {
      if (value) params.set(key, value)
    })
    params.set('near', snapPoint(view.longitude, view.latitude, view.zoom))
    return params.toString()
  }, [settled, view.latitude, view.longitude, view.zoom])

  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    fetchThreadGroups(Object.fromEntries(new URLSearchParams(query)), controller.signal)
      .then(({ data }) => {
        if (controller.signal.aborted) return
        const boxes = (data?.results ?? []).flatMap((group) =>
          group.bounds ? [group.bounds as Bounds] : [],
        )
        const found =
          data && boxes.length > 0
            ? {
                routeCount: data.route_count,
                bounds: boxes.reduce<Bounds>(
                  (all, box) => [
                    Math.min(all[0], box[0]),
                    Math.min(all[1], box[1]),
                    Math.max(all[2], box[2]),
                    Math.max(all[3], box[3]),
                  ],
                  boxes[0],
                ),
              }
            : null
        setAnswer({ query, found })
      })
      // Only an offer: without it the empty list says what it said before.
      .catch(() => undefined)
    return () => controller.abort()
  }, [enabled, query])

  return enabled && answer?.query === query ? answer.found : null
}
