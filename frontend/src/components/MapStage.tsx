import type { RefObject } from 'react'

import type { Filters } from '../discovery/types'
import type { Copy } from '../i18n/types'

export type MapStageProps = {
  mapNode: RefObject<HTMLDivElement | null>
  copy: Copy
  filters: Filters
  hoveredRouteId: string | null
  loading: boolean
  error: string | null
  /** Zoomed out further than the route data is served for. */
  zoomedOut?: boolean
  mapError: string | null
  mapMode: 'heatmap' | 'routes' | undefined
  routeCount: number
  /** False when the list already counts the routes in view. */
  showRouteCount: boolean
  onRetryMap: () => void
  onRetryData: () => void
}

export function MapStage({
  mapNode,
  copy,
  filters,
  hoveredRouteId,
  loading,
  error,
  zoomedOut = false,
  mapError,
  mapMode,
  routeCount,
  showRouteCount,
  onRetryMap,
  onRetryData,
}: MapStageProps) {
  return (
    <section className="map-stage" aria-label={copy.map}>
      <div
        ref={mapNode}
        className="map-canvas"
        role="application"
        aria-label={copy.interactiveMap}
        data-hovered-route={hoveredRouteId ?? undefined}
      />
      <div className="map-vignette" aria-hidden="true" />
      <div className="map-status" role="status">
        {zoomedOut && !mapError
          ? copy.mapZoomedOut
          : loading
            ? copy.mapLoading
            : error
              ? error
              : Object.values(filters).some(Boolean) && mapMode === 'heatmap'
                ? copy.filteredDensity
                : mapMode === 'heatmap'
                  ? copy.density
                  : showRouteCount
                    ? copy.routesInView(routeCount)
                    : null}
      </div>
      <div className="map-empty">
        {zoomedOut && !mapError ? (
          <strong>{copy.mapZoomedOut}</strong>
        ) : (
          (mapError || error) && (
            <>
              <strong>{mapError ?? copy.mapPaused}</strong>
              <button type="button" onClick={mapError ? onRetryMap : onRetryData}>
                {mapError ? copy.retryMap : copy.tryAgain}
              </button>
            </>
          )
        )}
      </div>
      <div className="map-legend">
        <span className="legend-line" /> {copy.selected} <span className="legend-muted" />{' '}
        {copy.nearby}
      </div>
    </section>
  )
}
