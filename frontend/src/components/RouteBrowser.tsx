import { useState, type RefObject } from 'react'

import { isPlaceName, usePlaces, type Place } from '../discovery/places'
import {
  formatKilometres,
  formatMetres,
  hasElevation,
  hasMetric,
  routeHeading,
} from './RouteDetailParts'

function formatKilometreRange(
  low: string | number | null,
  high: string | number | null,
  language: Language,
): string {
  const lowKm = formatKilometres(low, language)
  const highKm = formatKilometres(high, language)
  return lowKm === highKm ? lowKm : `${lowKm.replace(/\s*km$/, '')}–${highKm}`
}
import { filtersChanged } from '../discovery/state'
import { RouteFilters } from './RouteFilters'
import { SidebarFooter } from './SidebarFooter'
import { interactionFromClick, type InteractionMode } from './interaction'
import type { Filters, Route } from '../discovery/types'
import type { Elsewhere } from '../discovery/useElsewhere'
import type { ThreadGroup } from '../discovery/useThreadGroups'
import type { Copy, Language } from '../i18n/types'

type ViewportMode = 'heatmap' | 'routes' | undefined

type RouteBrowserData = {
  filters: Filters
  routes: Route[]
  /** Thread groups; empty while a thread is open. */
  groups: ThreadGroup[]
  groupCount: number
  /** Matches outside the map view, when the view itself holds none. */
  elsewhere: Elsewhere | null
  openThread: ThreadGroup['thread'] | null
  count: number
  next: string | null
  loading: boolean
  error: string | null
  loadingMore: boolean
  loadMoreError: string | null
  loadMoreRetryable: boolean
  selectedId: string | null
  hoveredRouteId: string | null
  viewportOnly: boolean
  viewportMode: ViewportMode
}

type RouteBrowserUi = {
  categoriesEnabled: boolean
  panelOpen: boolean
  mobileSelectionActive: boolean
  panelToggleLabel: string
  showFooter: boolean
}

type RouteBrowserActions = {
  onPanelToggle: () => void
  onUpdateFilter: (key: keyof Filters, value: string) => void
  onResetFilters: () => void
  onViewportOnlyChange: (value: boolean) => void
  onRetry: () => void
  onHover: (id: string | null) => void
  onSelectRoute: (id: string, interaction: InteractionMode) => void
  onLoadMore: () => void
  onToggleLanguage: () => void
  onOpenThread: (group: ThreadGroup) => void
  onShowElsewhere: () => void
  onShowPlace: (place: Place) => void
  onCloseThread: () => void
}

export type RouteBrowserProps = {
  panelNode: RefObject<HTMLElement | null>
  copy: Copy
  language: Language
  data: RouteBrowserData
  ui: RouteBrowserUi
  actions: RouteBrowserActions
}

export function RouteBrowser({ panelNode, copy, language, data, ui, actions }: RouteBrowserProps) {
  const {
    filters,
    routes,
    groups,
    groupCount,
    elsewhere,
    openThread,
    count,
    next,
    loading,
    error,
    loadingMore,
    loadMoreError,
    loadMoreRetryable,
    selectedId,
    hoveredRouteId,
    viewportOnly,
    viewportMode,
  } = data
  const { categoriesEnabled, panelOpen, mobileSelectionActive, panelToggleLabel, showFooter } = ui
  const {
    onPanelToggle,
    onUpdateFilter,
    onResetFilters,
    onViewportOnlyChange,
    onRetry,
    onHover,
    onSelectRoute,
    onLoadMore,
    onToggleLanguage,
    onOpenThread,
    onShowElsewhere,
    onShowPlace,
    onCloseThread,
  } = actions
  const [searching, setSearching] = useState(false)
  const places = usePlaces(filters.search, searching)
  const showPlace = (place: Place) => {
    setSearching(false)
    // Folds the phone keyboard, which covers the list.
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
    onShowPlace(place)
  }
  const routeCard = (route: Route) => {
    const { name, byline } = routeHeading(route, language)
    return (
      <button
        key={route.id}
        type="button"
        className={`route-card ${route.id === selectedId ? 'is-selected' : ''} ${route.id === hoveredRouteId ? 'is-hovered' : ''}`}
        aria-current={route.id === selectedId ? 'true' : undefined}
        onMouseEnter={() => onHover(route.id)}
        onMouseLeave={() => onHover(null)}
        onFocus={() => onHover(route.id)}
        onBlur={() => onHover(null)}
        onClick={(event) => onSelectRoute(route.id, interactionFromClick(event.detail))}
        data-route-id={route.id}
      >
        <span className="route-card-strip" aria-hidden="true" />
        <span className="route-card-body">
          <span className="route-card-title">{name}</span>
          {byline && <span className="route-card-byline">{byline}</span>}
          {(hasMetric(route.distance_m) || (categoriesEnabled && route.categories[0])) && (
            <span className="route-card-meta">
              {hasMetric(route.distance_m) && (
                <span>{formatKilometres(route.distance_m, language)}</span>
              )}
              {hasElevation(route) && <span>↑ {formatMetres(route.ascent_m, language)}</span>}
              {categoriesEnabled && route.categories[0] && <span>{route.categories[0].name}</span>}
            </span>
          )}
        </span>
      </button>
    )
  }

  return (
    <aside
      ref={panelNode}
      className={`route-panel ${panelOpen ? 'is-open' : 'is-collapsed'}`}
      aria-label={copy.searchRoutes}
    >
      <button
        type="button"
        className="panel-toggle"
        data-sheet-handle
        onClick={onPanelToggle}
        disabled={mobileSelectionActive}
        aria-expanded={panelOpen}
        aria-controls="route-browser"
        aria-label={panelToggleLabel}
      >
        <span className="panel-toggle-strip" aria-hidden="true" />
        <span className="panel-toggle-tab" aria-hidden="true">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none">
            <path
              d={panelOpen ? 'M15 5 8 12l7 7' : 'm9 5 7 7-7 7'}
              stroke="currentColor"
              strokeWidth="2.4"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </span>
        <span className="panel-toggle-handle" aria-hidden="true" />
      </button>
      <h1 className="sr-only">{copy.heading}</h1>
      <div
        className="panel-search"
        onFocus={(event) => {
          if ((event.target as HTMLElement).matches('input[type="search"]')) setSearching(true)
        }}
        onBlur={(event) => {
          const next = event.relatedTarget
          if (!next?.closest('.search-field, .place-suggestions')) setSearching(false)
        }}
      >
        <label className="search-field">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <circle cx="10.5" cy="10.5" r="6.5" stroke="currentColor" strokeWidth="2" />
            <path
              d="M15.5 15.5 21 21"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
            />
          </svg>
          <span className="sr-only">{copy.searchRoutes}</span>
          <input
            type="search"
            aria-label={copy.searchRoutes}
            maxLength={200} // MAX_SEARCH_CHARS of the API
            value={filters.search}
            enterKeyHint="search"
            onChange={(event) => {
              setSearching(true)
              onUpdateFilter('search', event.target.value)
            }}
            onKeyDown={(event) => {
              if (event.key === 'Escape') setSearching(false)
              if (event.key !== 'Enter') return
              if (places[0] && isPlaceName(places[0], filters.search)) showPlace(places[0])
              else if (window.innerWidth <= 700) event.currentTarget.blur()
            }}
            // On a phone the wordmark shares the field, so the hint is shorter.
            placeholder={
              typeof window !== 'undefined' && window.innerWidth <= 700
                ? copy.searchPlaceholderShort
                : copy.searchPlaceholder
            }
          />
          {!filters.search && (
            // The phone layout shows the wordmark inside the search field until a search starts.
            <span className="search-wordmark" aria-hidden="true">
              <span className="wordmark-bike">Bike</span>
              <span className="wordmark-mapy">Mapy</span>
            </span>
          )}
        </label>
        {places.length > 0 && (
          <ul className="place-suggestions" aria-label={copy.places}>
            {places.map((place) => (
              <li key={place.name}>
                <button
                  type="button"
                  // The field keeps the focus, or the list would be gone before the click.
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => showPlace(place)}
                >
                  {copy.routesAround(place.name)}
                </button>
              </li>
            ))}
          </ul>
        )}
        <RouteFilters
          copy={copy}
          language={language}
          filters={filters}
          categoriesEnabled={categoriesEnabled}
          viewportOnly={viewportOnly}
          onUpdateFilter={onUpdateFilter}
          onViewportOnlyChange={onViewportOnlyChange}
        />
        {viewportOnly && viewportMode === 'heatmap' && (
          <small className="viewport-hint">{copy.viewportHint}</small>
        )}
      </div>
      <div id="route-browser" className="panel-content">
        <div className="results-heading" data-sheet-handle>
          <h2>{loading ? copy.reading : error ? copy.unavailable : copy.resultHeading}</h2>
          <span className="results-count">{!loading && !error && copy.routeCount(count)}</span>
          {elsewhere && (
            // The collapsed phone sheet shows only this heading.
            <button type="button" className="clear-filters phone-only" onClick={onShowElsewhere}>
              {copy.showElsewhere(elsewhere.routeCount)}
            </button>
          )}
          {filtersChanged(filters) && (
            <button type="button" className="clear-filters" onClick={onResetFilters}>
              {copy.clearFilters}
            </button>
          )}
        </div>
        {error && (
          <div className="notice error-notice">
            <strong>{copy.lostConnection}</strong>
            <span>{copy.checkApi}</span>
            <button type="button" onClick={onRetry}>
              {copy.retry}
            </button>
          </div>
        )}
        {!loading && !error && (openThread ? routes.length : groups.length) === 0 && (
          <div className="notice">
            <strong>{elsewhere ? copy.noneInView : copy.noMatches}</strong>
            <span>{elsewhere ? copy.foundElsewhere : copy.widerSearch}</span>
            {elsewhere && (
              <button type="button" onClick={onShowElsewhere}>
                {copy.showElsewhere(elsewhere.routeCount)}
              </button>
            )}
            {!elsewhere && (
              <button type="button" onClick={onResetFilters}>
                {copy.clearFilters}
              </button>
            )}
          </div>
        )}
        <nav className="route-list" aria-label={copy.routes} tabIndex={-1}>
          {openThread && (
            <div className="thread-heading">
              <button type="button" className="thread-back" onClick={onCloseThread}>
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <path
                    d="M15 5 8 12l7 7"
                    stroke="currentColor"
                    strokeWidth="2.4"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
                {copy.allThreads}
              </button>
              <h3>{openThread.title || routes[0]?.sources[0]?.posts[0]?.thread_title}</h3>
            </div>
          )}
          {openThread
            ? routes.map(routeCard)
            : groups.map((group) =>
                group.route ? (
                  routeCard(group.route)
                ) : (
                  <button
                    key={`thread-${group.thread.id}`}
                    type="button"
                    className="route-card thread-card"
                    onClick={() => onOpenThread(group)}
                    aria-label={copy.openThread(group.thread.title, group.route_count)}
                  >
                    <span className="route-card-strip" aria-hidden="true" />
                    <span className="route-card-body">
                      <span className="route-card-title">{group.thread.title}</span>
                      <span className="route-card-meta">
                        <span className="thread-count">{copy.routeCount(group.route_count)}</span>
                        {hasMetric(group.min_distance_m) && hasMetric(group.max_distance_m) && (
                          <span>
                            {formatKilometreRange(
                              group.min_distance_m,
                              group.max_distance_m,
                              language,
                            )}
                          </span>
                        )}
                      </span>
                    </span>
                    <svg
                      className="thread-chevron"
                      width="16"
                      height="16"
                      viewBox="0 0 24 24"
                      fill="none"
                      aria-hidden="true"
                    >
                      <path
                        d="m9 5 7 7-7 7"
                        stroke="currentColor"
                        strokeWidth="2.4"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </svg>
                  </button>
                ),
              )}
        </nav>
        {!loading && !error && !openThread && groupCount > groups.length && (
          <p className="route-pagination-complete">
            {copy.threadsShown(groups.length, groupCount)}
          </p>
        )}
        {!loading && !error && openThread && routes.length > 0 && (
          <div className="route-pagination" aria-live="polite">
            <span className="route-progress" role="status">
              {copy.resultsProgress(routes.length, count)}
            </span>
            {loadMoreError ? (
              <div className="route-pagination-error">
                <span>{loadMoreRetryable ? copy.loadMoreFailed : copy.incompleteResults}</span>
                {loadMoreRetryable && (
                  <button type="button" onClick={onLoadMore} disabled={loadingMore}>
                    {copy.retryLoadMore}
                  </button>
                )}
              </div>
            ) : next ? (
              <button
                type="button"
                onClick={onLoadMore}
                disabled={loadingMore}
                aria-busy={loadingMore}
              >
                {loadingMore ? copy.loadingMore : copy.loadMore}
              </button>
            ) : routes.length >= count ? (
              <span className="route-pagination-complete">{copy.allResultsLoaded}</span>
            ) : (
              <span className="route-pagination-complete">{copy.incompleteResults}</span>
            )}
          </div>
        )}
        {showFooter && (
          <SidebarFooter copy={copy} language={language} onToggleLanguage={onToggleLanguage} />
        )}
      </div>
    </aside>
  )
}
