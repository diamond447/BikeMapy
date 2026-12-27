/* eslint-disable react-refresh/only-export-components -- state helpers are exported for interaction tests. */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'

import { trackProductEvent } from './analytics'
import { staticCatalogueUrl } from './api/client'
import { normalizePublicSiteUrl, routeUrl } from './siteMetadata'
import { reportsEnabled } from './buildConfig'
import { useRouteList } from './discovery/useRouteList'
import { useElsewhere } from './discovery/useElsewhere'
import { useThreadGroups, type ThreadGroup } from './discovery/useThreadGroups'
import { placeArea, type Place } from './discovery/places'
import type { OpenThread } from './discovery/types'
import { useViewport } from './discovery/useViewport'
import { useSelectedRoute } from './discovery/useSelectedRoute'
import { useReport } from './discovery/useReport'
import { useMapStage } from './discovery/useMapStage'
import {
  nextSheetPosition,
  sheetHeightCss,
  sheetHeightPx,
  type SheetPosition,
} from './discovery/sheet'
import { useSheetDrag } from './discovery/useSheetDrag'
import { RouteBrowser } from './components/RouteBrowser'
import { RouteDetail } from './components/RouteDetail'
import { ReportDialog } from './components/ReportDialog'
import { MapStage } from './components/MapStage'
import type { InteractionMode } from './components/interaction'
import { translations } from './i18n/translations'
import type { Language } from './i18n/types'
import {
  INITIAL_FILTERS,
  STORAGE_KEY,
  categoriesEnabled,
  normalizeFilters,
  parseState,
  stepsToResults,
  writeUrl,
} from './discovery/state'
import type { Filters, ViewState } from './discovery/types'
import { routePageUrl } from './routePages'
import { useRouteSnapshot } from './discovery/routeSnapshot'

export { geometryBounds, geometryCoordinates } from './discovery/geometry'
export { categoriesEnabled, normalizeFilters, parseState, writeUrl } from './discovery/state'

const PUBLIC_SITE_URL = normalizePublicSiteUrl(import.meta.env.VITE_PUBLIC_SITE_URL)
const LANGUAGE_KEY = 'bikemapy:language'
// Off in preview builds, which are read-only.
const REPORTS_ENABLED = reportsEnabled(import.meta.env.VITE_ENABLE_REPORTS)

/** From a route already open, the list is one entry further back; a shared link has none. */
const nextSteps = (selectedId: string | null) =>
  selectedId === null ? 1 : stepsToResults() && stepsToResults() + 1

function initialLanguage(): Language {
  try {
    const saved = localStorage.getItem(LANGUAGE_KEY)
    if (saved === 'en' || saved === 'cs') return saved
  } catch {
    /* private browsing */
  }
  return navigator.language.toLowerCase().startsWith('cs') ? 'cs' : 'en'
}

function setMeta(name: string, content: string, property = false) {
  const attribute = property ? 'property' : 'name'
  let element = document.head.querySelector<HTMLMetaElement>(`meta[${attribute}="${name}"]`)
  if (!element) {
    element = document.createElement('meta')
    element.setAttribute(attribute, name)
    document.head.appendChild(element)
  }
  element.content = content
}

function setCanonical(href: string) {
  let link = document.head.querySelector<HTMLLinkElement>('link[rel="canonical"]')
  if (!link) {
    link = document.createElement('link')
    link.rel = 'canonical'
    document.head.appendChild(link)
  }
  link.href = href
}

function App() {
  const initial = useMemo(parseState, [])
  const [language, setLanguage] = useState<Language>(initialLanguage)
  const copy = translations[language]
  const categoriesEnabledForBuild = categoriesEnabled()
  const [filters, setFilters] = useState<Filters>(() => normalizeFilters(initial.filters))
  const [view, setView] = useState<ViewState>(initial.view)
  const [selectedId, setSelectedId] = useState<string | null>(initial.routeId)
  const [openThread, setOpenThread] = useState<OpenThread | null>(initial.thread)
  const [overlap, setOverlap] = useState<string[]>([])
  const [profileCursor, setProfileCursor] = useState<number | null>(null)
  const isMobileViewport = typeof window !== 'undefined' && window.innerWidth <= 700
  const [panelOpen, setPanelOpen] = useState(!isMobileViewport)
  const [mobileSheetPosition, setMobileSheetPosition] = useState<SheetPosition>(
    // A shared route link opens with its detail showing.
    isMobileViewport ? (initial.routeId ? 'half' : 'collapsed') : 'full',
  )
  const [hoveredRouteId, setHoveredRouteId] = useState<string | null>(null)
  const [mapLoaded, setMapLoaded] = useState(false)
  // A shared link moves the map to its route first; until then nothing asks for the routes of
  // the default view.
  const [openingLink, setOpeningLink] = useState(initial.routeId !== null)
  const mapReady = mapLoaded && !openingLink
  const [viewportOnly, setViewportOnly] = useState(initial.viewportOnly)
  const [retryToken, setRetryToken] = useState(0)
  const [mapRetry, setMapRetry] = useState(0)
  const [shareState, setShareState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const trackedRouteRef = useRef<string | null>(null)
  const mapNode = useRef<HTMLDivElement>(null)
  const shellNode = useRef<HTMLElement>(null)
  const sheetNode = useRef<HTMLDivElement>(null)
  const panelNode = useRef<HTMLElement>(null)
  const detailNode = useRef<HTMLElement>(null)
  const detailHeadingNode = useRef<HTMLHeadingElement>(null)
  const originatingRouteRef = useRef<string | null>(initial.routeId)
  const keyboardSelectionRef = useRef(false)
  const pendingDetailFocusRef = useRef(false)
  const pendingRouteListFocusRef = useRef<string | null>(null)
  // How high the phone sheet was when the visitor opened a route.
  const resultsSheetRef = useRef<SheetPosition>('half')
  // Set while a close button goes back in the history to the list.
  const closingRef = useRef<{ interaction: InteractionMode; keepMap: boolean } | null>(null)
  // Someone else's link does not become this visitor's saved filters, until they change them.
  const rememberFiltersRef = useRef(window.location.search === '')
  const {
    routes,
    count,
    next,
    loading,
    loadingMore,
    loadMore,
    loadMoreError,
    loadMoreRetryable,
    error,
  } = useRouteList(
    filters,
    view,
    // An open thread lists all its routes, framed on the map, whatever the view.
    openThread ? false : viewportOnly,
    retryToken,
    copy,
    openThread?.id ?? null,
    openThread !== null,
  )
  const threadGroups = useThreadGroups(
    filters,
    view,
    viewportOnly,
    retryToken,
    copy,
    openThread === null && !openingLink,
  )
  const elsewhere = useElsewhere(
    filters,
    view,
    viewportOnly &&
      openThread === null &&
      !threadGroups.loading &&
      !threadGroups.error &&
      threadGroups.groups.length === 0,
  )
  const routeSnapshot = useRouteSnapshot()
  const viewport = useViewport(
    view,
    filters,
    // Wait briefly for the snapshot, so its first view sends no viewport request.
    mapReady && routeSnapshot.settled,
    retryToken,
    copy,
    openThread?.id ?? null,
    routeSnapshot.snapshot !== null,
    staticCatalogueUrl ? (routeSnapshot.snapshot?.featureIds ?? null) : null,
  )
  const selectedState = useSelectedRoute(
    selectedId,
    // The same retry as the map's: when the server is back, one press loads everything.
    retryToken,
    copy,
  )
  const {
    geometry: selected,
    record: selectedRecord,
    metadataError: selectedMetadataError,
    geometryError: selectedGeometryError,
    metadataLoading: selectedMetadataLoading,
    geometryLoading: selectedGeometryLoading,
  } = selectedState
  useEffect(() => {
    if (selected || selectedGeometryError || selectedId !== initial.routeId) setOpeningLink(false)
  }, [initial.routeId, selected, selectedGeometryError, selectedId])
  const displayRoutes = useMemo(
    () =>
      openThread
        ? routes
        : threadGroups.groups.flatMap((group) => (group.route ? [group.route] : [])),
    [openThread, routes, threadGroups.groups],
  )
  const listedRoute = displayRoutes.find((route) => route.id === selectedId)
  // The detail adds its own fields to the list summary, or stands in for a
  // route outside the loaded list.
  const selectedRoute = useMemo(
    () => (listedRoute ? { ...selectedRecord, ...listedRoute } : selectedRecord),
    [listedRoute, selectedRecord],
  )
  // "Link copied" belongs to the route it was copied for.
  useEffect(() => setShareState('idle'), [selectedId])
  const report = useReport(selectedRoute, copy, REPORTS_ENABLED)
  const mobileSelectionActive = Boolean(selectedId && window.innerWidth <= 700)
  const selectionVisible = Boolean(
    selectedId &&
    (selectedRoute ||
      selectedMetadataLoading ||
      selectedGeometryLoading ||
      selectedMetadataError ||
      selectedGeometryError),
  )
  const selectedIndex = overlap.indexOf(selectedId ?? '')
  // Without an open thread the list shows thread groups; a lone route stands in for its group.
  const permanentRouteUrl = selectedRoute
    ? staticCatalogueUrl
      ? routePageUrl(PUBLIC_SITE_URL, selectedRoute)
      : routeUrl(PUBLIC_SITE_URL, selectedRoute.id, selectedRoute.slug)
    : ''
  const panelToggleLabel =
    window.innerWidth <= 700
      ? mobileSheetPosition === 'collapsed'
        ? copy.showRoutes
        : mobileSheetPosition === 'half'
          ? copy.sheetHalf
          : copy.hideRoutes
      : panelOpen
        ? copy.hideRoutes
        : copy.showRoutes

  useEffect(() => {
    if (!selectedId || trackedRouteRef.current === selectedId) return
    trackedRouteRef.current = selectedId
    trackProductEvent('route_detail_view', selectedId)
  }, [selectedId])

  useEffect(() => {
    try {
      localStorage.setItem(LANGUAGE_KEY, language)
    } catch {
      /* private browsing */
    }
    document.documentElement.lang = language
    const title = selectedRoute ? `${selectedRoute.title} · BikeMapy` : copy.siteTitle
    const description = selectedRoute
      ? `${selectedRoute.title}. ${copy.intro}`
      : copy.siteDescription
    document.title = title
    setMeta('description', description)
    setMeta('og:title', title, true)
    setMeta('og:description', description, true)
    setMeta('og:type', selectedRoute ? 'article' : 'website', true)
    setMeta('og:site_name', 'BikeMapy', true)
    setMeta('og:locale', language === 'cs' ? 'cs_CZ' : 'en_US', true)
    setMeta('og:url', permanentRouteUrl || `${PUBLIC_SITE_URL}/`, true)
    setCanonical(permanentRouteUrl || `${PUBLIC_SITE_URL}/`)
  }, [copy.intro, copy.siteDescription, copy.siteTitle, language, permanentRouteUrl, selectedRoute])
  const selectRoute = useCallback(
    (id: string | null, push = true, interaction: InteractionMode = 'programmatic') => {
      if (!id) {
        trackedRouteRef.current = null
        pendingDetailFocusRef.current = false
        pendingRouteListFocusRef.current =
          interaction === 'keyboard' ? originatingRouteRef.current : null
        originatingRouteRef.current = null
        keyboardSelectionRef.current = false
      } else {
        pendingDetailFocusRef.current = interaction === 'keyboard'
        originatingRouteRef.current = id
        keyboardSelectionRef.current = interaction === 'keyboard'
        pendingRouteListFocusRef.current = null
      }
      if (id && !selectedId) resultsSheetRef.current = mobileSheetPosition
      setSelectedId(id)
      setOverlap(id ? [id] : [])
      if (window.innerWidth <= 700) {
        if (id) {
          // Half way up, so the route stays in view above its detail.
          setPanelOpen(false)
          setMobileSheetPosition('half')
        } else if (interaction === 'keyboard') {
          setPanelOpen(true)
          setMobileSheetPosition('half')
        } else {
          setMobileSheetPosition('collapsed')
        }
      } else if (id) {
        // The detail shows in the side panel, so a hidden panel comes back.
        setPanelOpen(true)
      }
      if (push)
        writeUrl(
          filters,
          view,
          id,
          'push',
          viewportOnly,
          null,
          openThread,
          id ? nextSteps(selectedId) : 0,
        )
    },
    [filters, mobileSheetPosition, openThread, selectedId, view, viewportOnly],
  )

  useEffect(() => {
    if (!selectionVisible || !pendingDetailFocusRef.current) return
    const heading = detailHeadingNode.current
    if (!heading) return
    pendingDetailFocusRef.current = false
    heading.focus()
  }, [selectedId, selectedRoute, selectionVisible])

  useEffect(() => {
    if (selectionVisible || !pendingRouteListFocusRef.current) return
    const routeId = pendingRouteListFocusRef.current
    pendingRouteListFocusRef.current = null
    const card = Array.from(document.querySelectorAll<HTMLButtonElement>('.route-card')).find(
      (candidate) => candidate.dataset.routeId === routeId,
    )
    ;(card ?? document.querySelector<HTMLElement>('.route-list'))?.focus()
  }, [selectionVisible])
  const filtersRef = useRef(filters)
  const viewRef = useRef(view)
  const viewportOnlyRef = useRef(viewportOnly)
  const openThreadRef = useRef(openThread)
  filtersRef.current = filters
  viewRef.current = view
  viewportOnlyRef.current = viewportOnly
  openThreadRef.current = openThread
  const mapStage = useMapStage({
    mapNode,
    view,
    mapData: viewport.data,
    snapshot: routeSnapshot.snapshot,
    snapshotFilter: viewport.snapshotFilter,
    routesLoading: viewport.loading,
    onSnapshotError: routeSnapshot.fail,
    selected,
    selectedId,
    hoveredRouteId,
    mobileSheetHeight: sheetHeightPx(mobileSheetPosition, window.innerHeight),
    mapRetry,
    profileCursor,
    copy,
    onViewChange: setView,
    onRouteClick: (ids) => {
      pendingDetailFocusRef.current = false
      originatingRouteRef.current = ids[0]
      keyboardSelectionRef.current = false
      pendingRouteListFocusRef.current = null
      if (!selectedId) resultsSheetRef.current = mobileSheetPosition
      setOverlap(ids)
      setSelectedId(ids[0])
      if (window.innerWidth <= 700) {
        // A route tapped on the phone map opens its detail half way up, over the map.
        setPanelOpen(false)
        setMobileSheetPosition('half')
      } else {
        setPanelOpen(true)
      }
      writeUrl(
        filtersRef.current,
        viewRef.current,
        ids[0],
        'push',
        viewportOnlyRef.current,
        null,
        openThreadRef.current,
        nextSteps(selectedId),
      )
    },
    onHover: setHoveredRouteId,
    onReady: setMapLoaded,
  })
  const { jumpTo, fitArea } = mapStage
  // Opening and closing a thread are steps in the history: Back returns to the list, not
  // away from the site.
  const openThreadGroup = (group: ThreadGroup) => {
    setOpenThread(group.thread)
    writeUrl(filters, view, null, 'push', viewportOnly, null, group.thread, 1)
    if (group.bounds) fitArea(group.bounds as [number, number, number, number])
  }
  const closeThread = () => {
    if (stepsToResults()) window.history.back()
    else {
      setOpenThread(null)
      writeUrl(filters, view, null, 'push', viewportOnly)
    }
  }
  const showPlace = (place: Place) => {
    // The map shows the town, so its name is no longer a text to look for in the titles.
    setFilters((current) => ({ ...current, search: '' }))
    setViewportOnly(true)
    if (selectedId) selectRoute(null, false)
    setOpenThread(null)
    fitArea(placeArea(place))
  }

  useEffect(() => {
    if (selectedId && window.innerWidth <= 700) {
      setPanelOpen(false)
    }
  }, [selectedId])
  useEffect(() => {
    try {
      if (rememberFiltersRef.current)
        localStorage.setItem(STORAGE_KEY, JSON.stringify({ filters, viewportOnly }))
    } catch {
      /* private browsing */
    }
    writeUrl(filters, view, selectedId, 'replace', viewportOnly, selectedRoute?.slug, openThread)
  }, [filters, openThread, selectedRoute?.slug, selectedId, view, viewportOnly])
  useEffect(() => {
    const handlePopState = () => {
      const next = parseState()
      const closing = closingRef.current
      closingRef.current = null
      const returningToResults = !next.routeId && Boolean(selectedId)
      const focusInDetail = Boolean(
        detailNode.current && detailNode.current.contains(document.activeElement),
      )
      const restoreResultsFocus =
        returningToResults &&
        (closing
          ? closing.interaction === 'keyboard'
          : keyboardSelectionRef.current || focusInDetail)
      setFilters(normalizeFilters(next.filters))
      if (!closing?.keepMap) {
        setView(next.view)
        jumpTo(next.view)
      }
      setSelectedId(next.routeId)
      setOpenThread(next.thread)
      setOverlap(next.routeId ? [next.routeId] : [])
      setViewportOnly(next.viewportOnly)
      pendingDetailFocusRef.current = false
      pendingRouteListFocusRef.current = restoreResultsFocus
        ? (originatingRouteRef.current ?? selectedId)
        : null
      originatingRouteRef.current = next.routeId
      keyboardSelectionRef.current = false
      if (returningToResults && window.innerWidth <= 700) {
        const sheet = restoreResultsFocus
          ? 'half'
          : closing?.keepMap
            ? 'collapsed'
            : resultsSheetRef.current
        setPanelOpen(sheet !== 'collapsed')
        setMobileSheetPosition(sheet)
      }
    }
    window.addEventListener('popstate', handlePopState)
    return () => window.removeEventListener('popstate', handlePopState)
  }, [jumpTo, selectedId])
  // "Back to results" is the browser's Back: the list and the map as they were, and no closed
  // route left in the history. The cross keeps the map where it is.
  const closeRoute = (interaction: InteractionMode, keepMap: boolean) => {
    const steps = stepsToResults()
    if (!steps) {
      selectRoute(null, true, interaction)
      return
    }
    trackedRouteRef.current = null
    closingRef.current = { interaction, keepMap }
    window.history.go(-steps)
  }
  const updateFilter = (key: keyof Filters, value: string) => {
    rememberFiltersRef.current = true
    setFilters((current) => ({ ...current, [key]: value }))
  }
  const resetFilters = () => {
    rememberFiltersRef.current = true
    setFilters(INITIAL_FILTERS)
  }
  const retry = () => setRetryToken((current) => current + 1)
  const copyPermanentLink = async () => {
    if (!permanentRouteUrl) return
    // A phone offers the apps to send the link with; a computer copies it.
    if (navigator.share && window.matchMedia?.('(pointer: coarse)').matches) {
      try {
        await navigator.share({ title: selectedRoute?.title, url: permanentRouteUrl })
        return
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') return
      }
    }
    try {
      await navigator.clipboard.writeText(permanentRouteUrl)
      setShareState('copied')
    } catch {
      setShareState('failed')
    }
  }
  const toggleLanguage = () => setLanguage((current) => (current === 'en' ? 'cs' : 'en'))
  const setSheetPosition = (position: SheetPosition) => {
    if (position === 'collapsed') {
      setPanelOpen(false)
      setMobileSheetPosition('collapsed')
    } else {
      setPanelOpen(true)
      setMobileSheetPosition(position)
    }
  }
  useSheetDrag(shellNode, sheetNode, mobileSheetPosition, setSheetPosition)
  // On a phone the route detail shares the sheet; folding it keeps the route selected.
  const cycleSheet = () => setSheetPosition(nextSheetPosition(mobileSheetPosition))
  const nextOverlap = (direction: number) => {
    if (overlap.length < 2) return
    const nextIndex = (Math.max(0, selectedIndex) + direction + overlap.length) % overlap.length
    setSelectedId(overlap[nextIndex])
    writeUrl(filters, view, overlap[nextIndex], 'replace', viewportOnly, null, openThread)
  }
  const handlePanelToggle = () => {
    if (window.innerWidth <= 700) {
      setSheetPosition(nextSheetPosition(mobileSheetPosition))
    } else setSheetPosition(panelOpen ? 'collapsed' : 'full')
  }
  return (
    <main
      ref={shellNode}
      className="app-shell"
      data-sheet-position={mobileSheetPosition}
      style={
        {
          '--mobile-sheet-height': sheetHeightCss(mobileSheetPosition),
        } as CSSProperties
      }
    >
      <span className="sr-only" data-testid="sheet-position" data-position={mobileSheetPosition}>
        {mobileSheetPosition}
      </span>
      <a className="skip-link" href="#route-browser">
        {copy.routes}
      </a>
      <header className="topbar">
        <a className="wordmark" href="/" aria-label={copy.home}>
          <span className="wordmark-bike">Bike</span>
          <span className="wordmark-mapy">Mapy</span>
        </a>
      </header>
      <MapStage
        mapNode={mapNode}
        copy={copy}
        filters={filters}
        hoveredRouteId={hoveredRouteId}
        loading={viewport.loading}
        error={viewport.error}
        zoomedOut={viewport.zoomedOut}
        mapError={mapStage.mapError}
        locationFailed={mapStage.locationFailed}
        mapMode={viewport.snapshotFilter ? 'routes' : viewport.data?.mode}
        routeCount={mapStage.snapshotRouteCount ?? viewport.data?.routes.length ?? 0}
        showRouteCount={!viewportOnly}
        onRetryMap={() => setMapRetry((current) => current + 1)}
        onRetryData={retry}
      />
      <div className="route-sheet" ref={sheetNode}>
        <RouteBrowser
          panelNode={panelNode}
          copy={copy}
          language={language}
          data={{
            filters,
            loading: openThread ? loading : threadGroups.loading,
            error: openThread ? error : threadGroups.error,
            routes: displayRoutes,
            groups: openThread ? [] : threadGroups.groups,
            groupCount: threadGroups.groupCount,
            elsewhere,
            openThread,
            count: openThread ? count : threadGroups.routeCount,
            next: openThread ? next : null,
            loadingMore,
            loadMoreError,
            loadMoreRetryable,
            selectedId,
            hoveredRouteId,
            viewportOnly,
            viewportMode: viewport.snapshotFilter ? 'routes' : viewport.data?.mode,
          }}
          ui={{
            categoriesEnabled: categoriesEnabledForBuild,
            panelOpen,
            mobileSelectionActive,
            panelToggleLabel,
            showFooter: !selectionVisible,
          }}
          actions={{
            onPanelToggle: handlePanelToggle,
            onUpdateFilter: updateFilter,
            onResetFilters: resetFilters,
            onViewportOnlyChange: setViewportOnly,
            onRetry: retry,
            onHover: setHoveredRouteId,
            onSelectRoute: (id, interaction) => selectRoute(id, true, interaction),
            onLoadMore: loadMore,
            onOpenThread: openThreadGroup,
            onShowElsewhere: () => elsewhere && fitArea(elsewhere.bounds),
            onShowPlace: showPlace,
            onCloseThread: closeThread,
            onToggleLanguage: toggleLanguage,
          }}
        />
        {selectionVisible && (
          <RouteDetail
            detailNode={detailNode}
            headingNode={detailHeadingNode}
            reportTriggerNode={report.triggerNode}
            copy={copy}
            language={language}
            data={{
              categoriesEnabled: categoriesEnabledForBuild,
              selectedRoute,
              selectedGone: selectedState.gone,
              selectedMetadataError,
              selectedGeometryError,
              selectedMetadataLoading,
              selectedGeometryLoading,
              overlap,
              selectedIndex,
              permanentRouteUrl,
              shareState,
              reportsEnabled: REPORTS_ENABLED,
              sheetToggleLabel:
                mobileSheetPosition === 'full' ? copy.collapseSheet : copy.expandSheet,
            }}
            actions={{
              onBack: (interaction) => closeRoute(interaction, false),
              onNextOverlap: nextOverlap,
              onRetry: retry,
              onCopyLink: copyPermanentLink,
              onOpenReport: report.openForm,
              onClose: (interaction) => closeRoute(interaction, true),
              onToggleLanguage: toggleLanguage,
              onProfileHover: setProfileCursor,
              onSheetToggle: cycleSheet,
            }}
          />
        )}
      </div>
      {report.open && selectedRoute && (
        <ReportDialog
          copy={copy}
          route={selectedRoute}
          controller={report}
          onCancel={() => report.setOpen(false)}
        />
      )}
    </main>
  )
}

export default App
