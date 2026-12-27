import { useState, type RefObject } from 'react'

import { downloadGpx } from '../gpxDownload'
import { trackProductEvent } from '../analytics'
import type { Route } from '../discovery/types'
import type { Copy, Language } from '../i18n/types'
import {
  ElevationProfile,
  RouteSources,
  formatKilometres,
  formatMetres,
  hasElevation,
  hasMetric,
  routeHeading,
} from './RouteDetailParts'
import { SidebarFooter } from './SidebarFooter'
import { interactionFromClick, type InteractionMode } from './interaction'

type RouteDetailData = {
  selectedRoute: Route | null | undefined
  selectedGone: boolean
  selectedMetadataError: string | null
  selectedGeometryError: string | null
  selectedMetadataLoading: boolean
  selectedGeometryLoading: boolean
  overlap: string[]
  selectedIndex: number
  permanentRouteUrl: string
  shareState: 'idle' | 'copied' | 'failed'
  reportsEnabled: boolean
  categoriesEnabled: boolean
  /** Phone sheet handle: what a tap on it does next. */
  sheetToggleLabel: string
}

type RouteDetailActions = {
  onBack: (interaction: InteractionMode) => void
  onNextOverlap: (direction: number) => void
  onRetry: () => void
  onCopyLink: () => void
  onOpenReport: () => void
  onClose: (interaction: InteractionMode) => void
  onToggleLanguage: () => void
  onProfileHover: (fraction: number | null) => void
  onSheetToggle: () => void
}

export type RouteDetailProps = {
  detailNode: RefObject<HTMLElement | null>
  headingNode: RefObject<HTMLHeadingElement | null>
  reportTriggerNode: RefObject<HTMLButtonElement | null>
  copy: Copy
  language: Language
  data: RouteDetailData
  actions: RouteDetailActions
}

export function RouteDetail({
  detailNode,
  headingNode,
  reportTriggerNode,
  copy,
  language,
  data,
  actions,
}: RouteDetailProps) {
  const {
    categoriesEnabled,
    selectedRoute,
    selectedGone,
    selectedMetadataError,
    selectedGeometryError,
    selectedMetadataLoading,
    selectedGeometryLoading,
    overlap,
    selectedIndex,
    permanentRouteUrl,
    shareState,
    sheetToggleLabel,
    reportsEnabled,
  } = data
  const {
    onBack,
    onNextOverlap,
    onRetry,
    onCopyLink,
    onOpenReport,
    onClose,
    onToggleLanguage,
    onProfileHover,
    onSheetToggle,
  } = actions
  // The route whose GPX the server refused.
  const [gpxFailedId, setGpxFailedId] = useState<string | null>(null)
  const heading = selectedRoute ? routeHeading(selectedRoute, language) : null
  const routeType =
    selectedRoute?.loop_status === 'loop'
      ? copy.loop.toLowerCase()
      : selectedRoute?.loop_status === 'point_to_point'
        ? copy.pointToPoint.toLowerCase()
        : ''
  const byline = [heading?.byline, routeType].filter(Boolean).join(' · ')
  const mapyUrl = selectedRoute?.sources[0]?.mapy_url
  const stats = selectedRoute
    ? [
        [
          copy.distance,
          selectedRoute.distance_m,
          formatKilometres(selectedRoute.distance_m, language),
        ],
        ...(hasElevation(selectedRoute)
          ? [
              [copy.ascent, selectedRoute.ascent_m, formatMetres(selectedRoute.ascent_m, language)],
              [
                copy.descent,
                selectedRoute.descent_m,
                formatMetres(selectedRoute.descent_m, language),
              ],
            ]
          : []),
      ].filter(([, value]) => hasMetric(value as string | null | undefined))
    : []
  const failed = Boolean(selectedMetadataError || selectedGeometryError)
  const status = selectedGone
    ? copy.routeGoneHint
    : (selectedMetadataError ??
      selectedGeometryError ??
      (selectedRoute
        ? selectedGeometryLoading
          ? copy.fullGeometryLoading
          : null
        : copy.detailsStillLoading))
  return (
    <section ref={detailNode} className="route-detail" aria-labelledby="route-detail-title">
      <button
        type="button"
        className="sheet-handle"
        data-sheet-handle
        aria-label={sheetToggleLabel}
        onClick={onSheetToggle}
      >
        <span aria-hidden="true" />
      </button>
      <div className="detail-topbar" data-sheet-handle>
        <button
          type="button"
          className="back-results"
          onClick={(event) => onBack(interactionFromClick(event.detail))}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M15 5 8 12l7 7"
              stroke="currentColor"
              strokeWidth="2.4"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
          {copy.backToResults}
        </button>
        {overlap.length > 1 && (
          <span className="overlap-picker">
            <button
              type="button"
              onClick={() => onNextOverlap(-1)}
              aria-label={copy.previousOverlap}
            >
              ‹
            </button>
            <span>
              {Math.max(1, selectedIndex + 1)} / {overlap.length}
            </span>
            <button type="button" onClick={() => onNextOverlap(1)} aria-label={copy.nextOverlap}>
              ›
            </button>
          </span>
        )}
        <button
          type="button"
          className="close-detail"
          onClick={(event) => onClose(interactionFromClick(event.detail))}
          aria-label={copy.closeDetails}
        >
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M6 6l12 12M18 6 6 18"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
            />
          </svg>
        </button>
      </div>
      <div className="detail-body">
        <div className="detail-heading">
          <span className="detail-strip" aria-hidden="true" />
          <div>
            <h2 id="route-detail-title" ref={headingNode} tabIndex={-1}>
              {heading?.name ??
                (selectedGone
                  ? copy.routeGone
                  : selectedMetadataLoading
                    ? copy.loadingRoute
                    : copy.route)}
            </h2>
            {byline && <p className="detail-byline">{byline}</p>}
          </div>
        </div>
        {selectedRoute?.reviewed && (
          <div className="reviewed-badge" title={copy.reviewedDisclaimer}>
            {copy.reviewed}
          </div>
        )}
        {stats.length > 0 && (
          <dl className="detail-stats">
            {stats.map(([label, , value]) => (
              <div key={label as string}>
                <dt>{label as string}</dt>
                <dd>{value as string}</dd>
              </div>
            ))}
          </dl>
        )}
        {/* The main actions come right under the figures, not below the profile. */}
        {selectedRoute && (
          <>
            <div className="detail-actions">
              {selectedRoute.gpx_download_url ? (
                <a
                  className="detail-primary"
                  href={selectedRoute.gpx_download_url}
                  download
                  onClick={(event) => {
                    trackProductEvent('gpx_download_click', selectedRoute.id)
                    event.preventDefault()
                    setGpxFailedId(null)
                    void downloadGpx(event.currentTarget.href, selectedRoute.title).then((saved) =>
                      setGpxFailedId(saved ? null : selectedRoute.id),
                    )
                  }}
                >
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                    <path
                      d="M12 4v11M7 10l5 5 5-5M5 20h14"
                      stroke="currentColor"
                      strokeWidth="2.2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                  {copy.gpxDownload}
                </a>
              ) : (
                <button
                  type="button"
                  className="detail-primary"
                  disabled
                  title={copy.gpxUnavailable}
                >
                  {copy.gpxDownload}
                </button>
              )}
              <div className="detail-secondary">
                {mapyUrl && (
                  <a
                    className="detail-link"
                    href={mapyUrl}
                    target="_blank"
                    rel="noreferrer"
                    aria-label={copy.mapyLink}
                    onClick={() => trackProductEvent('original_source_click', selectedRoute.id)}
                  >
                    {copy.openInMapy}
                  </a>
                )}
                <button type="button" className="detail-link" onClick={onCopyLink}>
                  {shareState === 'copied'
                    ? copy.copied
                    : shareState === 'failed'
                      ? copy.copyFailed
                      : copy.share}
                </button>
              </div>
              <a className="sr-only" href={permanentRouteUrl}>
                {copy.copyLink}
              </a>
            </div>
            {(selectedRoute.gpx_download_url === null || gpxFailedId === selectedRoute.id) && (
              <p className="gpx-notice" role="status">
                {copy.gpxUnavailable}
              </p>
            )}
          </>
        )}
        {selectedRoute?.elevation_profile && (
          <ElevationProfile
            points={selectedRoute.elevation_profile}
            copy={copy}
            language={language}
            onHover={onProfileHover}
          />
        )}
        {categoriesEnabled && selectedRoute && selectedRoute.categories.length > 0 && (
          <ul className="detail-categories" aria-label={copy.category}>
            {selectedRoute.categories.map((category) => (
              <li key={category.slug}>{category.name}</li>
            ))}
          </ul>
        )}
        {selectedRoute?.reviewed && (
          <p className="reviewed-disclaimer">{copy.reviewedDisclaimer}</p>
        )}
        {status && (
          <p className="detail-source" role="status">
            {status}
          </p>
        )}
        {failed && !selectedGone && (
          <button type="button" className="detail-retry" onClick={onRetry}>
            {copy.tryAgain}
          </button>
        )}
        {selectedRoute && (
          <>
            <RouteSources route={selectedRoute} copy={copy} language={language} />
            {reportsEnabled && (
              <button
                type="button"
                className="detail-report"
                ref={reportTriggerNode}
                onClick={onOpenReport}
              >
                {copy.report}
              </button>
            )}
          </>
        )}
        {/* At the end of the scrolling content, so it never covers the route. */}
        <SidebarFooter copy={copy} language={language} onToggleLanguage={onToggleLanguage} />
      </div>
    </section>
  )
}
