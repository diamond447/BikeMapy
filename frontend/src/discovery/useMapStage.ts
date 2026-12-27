import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import type {
  ExpressionSpecification,
  GeoJSONSource,
  LineLayerSpecification,
  Map as MapLibreMap,
} from 'maplibre-gl'
import { MAP_PROVIDER } from '../mapProvider'
import { loadMapLibre } from '../mapLibreLoader'
import { setMapLibreWorker } from '../maplibreWorker'
import { registerSnapshotProtocol } from '../snapshotProtocol'
import {
  SNAPSHOT_LAYER,
  SNAPSHOT_SOURCE,
  snapshotRouteId,
  type RouteSnapshot,
} from './routeSnapshot'
import { geometryBounds, pointAlong, routeEnds } from './geometry'
import { boundsAround } from './viewportGrid'
import type { Geometry, ViewState, SpatialRoute, ViewportResponse } from './types'
import type { Copy } from '../i18n/types'

const ROUTE_SOURCE = 'browse-routes'
const HEAT_SOURCE = 'browse-heatmap'
// Pixels around the pointer (mouse, finger) that still count as being on a route line.
const HIT_RADIUS = 8
const HIT_RADIUS_TOUCH = 12
const SELECTED_SOURCE = 'selected-route'
const ENDS_SOURCE = 'selected-route-ends'
const CURSOR_SOURCE = 'profile-cursor'
const SELECTED_RED = '#d34d32'
const isBaseMap = (sourceId: string | undefined) =>
  ![
    MAP_PROVIDER.overlaySource,
    ROUTE_SOURCE,
    HEAT_SOURCE,
    SELECTED_SOURCE,
    ENDS_SOURCE,
    CURSOR_SOURCE,
    SNAPSHOT_SOURCE,
  ].includes(sourceId)
// The snapshot's lines look like the viewport API's and sit at the same depth.
const SNAPSHOT_LAYERS = ['snapshot-routes-halo', 'snapshot-routes', 'snapshot-hovered'] as const
// Failed base map tiles in a row before the map says so; a phone's view needs about a dozen.
const BASE_TILE_FAILURES = 4
const ROUTE_LAYERS = ['browse-routes', 'snapshot-routes']

type MapLibreModule = typeof import('maplibre-gl')

// Every route is a solid line with a light casing that keeps neighbours apart.
// Widest with the whole country in view, where a thin line would vanish; thinner
// further out, so a continent of routes does not merge into one smudge, and
// thinner zoomed in, where the base map needs the room.
const ROUTE_HALO_PAINT: LineLayerSpecification['paint'] = {
  'line-color': '#fff8e6',
  'line-width': [
    'interpolate',
    ['linear'],
    ['zoom'],
    3,
    3,
    4,
    4,
    5,
    5.5,
    6.5,
    7,
    8,
    6.5,
    11,
    5,
    14,
    6,
  ],
  'line-opacity': 0.9,
}
const ROUTE_LINE_PAINT: LineLayerSpecification['paint'] = {
  // Dark blue stands out on the green and beige OSM map and stays apart
  // from the red selected route and the yellow hover.
  'line-color': '#1f3a93',
  'line-width': [
    'interpolate',
    ['linear'],
    ['zoom'],
    3,
    1.5,
    4,
    2.1,
    5,
    3.1,
    6.5,
    4.3,
    8,
    4,
    11,
    2.8,
    14,
    3.6,
  ],
  'line-opacity': 0.95,
}
const HOVER_PAINT: LineLayerSpecification['paint'] = {
  'line-color': '#e4d866',
  // Wider than any route line at every zoom, so the hover always shows.
  'line-width': ['interpolate', ['linear'], ['zoom'], 3, 4, 5, 5.5, 6.5, 7, 8, 6.5, 11, 5.5, 14, 7],
  'line-opacity': 0.9,
}
const ROUTE_LAYOUT: LineLayerSpecification['layout'] = { 'line-join': 'round', 'line-cap': 'round' }

/** Draws a small icon for the map; returns null where canvas is unavailable (tests). */
function drawIcon(size: number, draw: (context: CanvasRenderingContext2D) => void) {
  const ratio = 2
  const canvas = document.createElement('canvas')
  canvas.width = size * ratio
  canvas.height = size * ratio
  const context = canvas.getContext?.('2d')
  if (!context) return null
  context.scale(ratio, ratio)
  draw(context)
  return { image: context.getImageData(0, 0, size * ratio, size * ratio), pixelRatio: ratio }
}

function addRouteIcons(map: MapLibreMap) {
  if (typeof map.addImage !== 'function') return
  // A white chevron pointing along the line (east), rotated by the symbol layer.
  const arrow = drawIcon(12, (context) => {
    context.strokeStyle = '#ffffff'
    context.lineWidth = 2.6
    context.lineCap = 'round'
    context.lineJoin = 'round'
    context.beginPath()
    context.moveTo(3.5, 2.5)
    context.lineTo(8.5, 6)
    context.lineTo(3.5, 9.5)
    context.stroke()
  })
  // The finish: a chequered disc with a white rim.
  const finish = drawIcon(26, (context) => {
    context.fillStyle = '#ffffff'
    context.beginPath()
    context.arc(13, 13, 12.5, 0, Math.PI * 2)
    context.fill()
    context.save()
    context.beginPath()
    context.arc(13, 13, 10, 0, Math.PI * 2)
    context.clip()
    context.fillStyle = '#1d1f23'
    for (let row = 0; row < 4; row += 1)
      for (let column = 0; column < 4; column += 1)
        if ((row + column) % 2 === 0) context.fillRect(3 + column * 5, 3 + row * 5, 5, 5)
    context.restore()
    context.strokeStyle = 'rgba(0, 0, 0, 0.35)'
    context.lineWidth = 1
    context.beginPath()
    context.arc(13, 13, 12.5, 0, Math.PI * 2)
    context.stroke()
  })
  // The start: a green disc with a white rim.
  const start = drawIcon(24, (context) => {
    context.fillStyle = '#ffffff'
    context.beginPath()
    context.arc(12, 12, 11.5, 0, Math.PI * 2)
    context.fill()
    context.fillStyle = '#2e9d4a'
    context.beginPath()
    context.arc(12, 12, 8.5, 0, Math.PI * 2)
    context.fill()
  })
  if (arrow) map.addImage('route-arrow', arrow.image, { pixelRatio: arrow.pixelRatio })
  if (start) map.addImage('route-start', start.image, { pixelRatio: start.pixelRatio })
  if (finish) map.addImage('route-finish', finish.image, { pixelRatio: finish.pixelRatio })
}

type GeoJSONSourceData = Exclude<Parameters<GeoJSONSource['setData']>[0], string>
type GeoJSONFeature = Extract<GeoJSONSourceData, { type: 'FeatureCollection' }>['features'][number]
type GeoJSONGeometry = NonNullable<GeoJSONFeature['geometry']>

const asGeoJSONGeometry = (geometry: Geometry): GeoJSONGeometry =>
  geometry as unknown as GeoJSONGeometry

/** Fit the route above the sheet; a sheet pulled up high leaves the route behind it. */
const routePadding = (mobileSheetHeight: number) =>
  window.innerWidth <= 700
    ? {
        top: 80,
        right: 24,
        bottom: Math.min(mobileSheetHeight, window.innerHeight * 0.5) + 24,
        left: 24,
      }
    : { top: 120, right: 90, bottom: 100, left: 90 }

/** How many routes the snapshot draws in the view. */
function snapshotRoutesInView(map: MapLibreMap) {
  if (!map.getLayer('snapshot-routes')) return 0
  const features = map.queryRenderedFeatures({ layers: ['snapshot-routes'] })
  return new Set(features.map((feature) => feature.id)).size
}

type MapStageOptions = {
  mapNode: RefObject<HTMLDivElement | null>
  view: ViewState
  mapData: ViewportResponse | null
  /** The static route map, once loaded; its source stays while filters hide it. */
  snapshot: RouteSnapshot | null
  /** Draw the routes from the snapshot, filtered by this, instead of mapData. */
  snapshotFilter: ExpressionSpecification | null
  /** The viewport API is loading the routes the map shows next. */
  routesLoading: boolean
  /** The snapshot's tiles failed: the caller goes back to the viewport API. */
  onSnapshotError: () => void
  selected: SpatialRoute | null
  selectedId: string | null
  hoveredRouteId: string | null
  /** Height of the phone bottom sheet once it settles. */
  mobileSheetHeight: number
  mapRetry: number
  /** Share (0–1) of the selected route under the elevation profile pointer. */
  profileCursor: number | null
  copy: Pick<
    Copy,
    | 'mapStartError'
    | 'mapTilesError'
    | 'findMyLocation'
    | 'locationUnavailable'
    | 'zoomIn'
    | 'zoomOut'
  >
  onViewChange: (view: ViewState) => void
  onRouteClick: (ids: string[]) => void
  onHover: (id: string | null) => void
  onReady: (ready: boolean) => void
}

export function useMapStage({
  mapNode,
  view,
  mapData,
  snapshot,
  snapshotFilter,
  routesLoading,
  onSnapshotError,
  selected,
  selectedId,
  hoveredRouteId,
  mobileSheetHeight,
  mapRetry,
  profileCursor,
  copy,
  onViewChange,
  onRouteClick,
  onHover,
  onReady,
}: MapStageOptions) {
  const [mapReady, setMapReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [locationFailed, setLocationFailed] = useState(false)
  const mapRef = useRef<MapLibreMap | null>(null)
  const mapLibreRef = useRef<MapLibreModule | null>(null)
  const cameraSyncRef = useRef(false)
  const copyRef = useRef(copy)
  const viewRef = useRef(view)
  const snapshotRef = useRef(snapshot)
  const onSnapshotErrorRef = useRef(onSnapshotError)
  // The snapshot whose layers are on the map: after a refresh this is the older one until
  // the new layers are added, and nothing may touch layers in between.
  const [snapshotOnMap, setSnapshotOnMap] = useState<RouteSnapshot | null>(null)
  const snapshotShown = snapshot !== null && snapshotOnMap === snapshot
  const [snapshotRouteCount, setSnapshotRouteCount] = useState(0)
  // The snapshot's lines in view have loaded since its layers were last shown.
  const [snapshotDrawn, setSnapshotDrawn] = useState(false)
  useEffect(() => {
    copyRef.current = copy
    viewRef.current = view
    snapshotRef.current = snapshot
    onSnapshotErrorRef.current = onSnapshotError
  }, [copy, onSnapshotError, snapshot, view])

  // MapLibre takes the labels only once; the visitor may switch the language later.
  useEffect(() => {
    const label = (name: string, text: string) => {
      const button = mapNode.current?.querySelector<HTMLButtonElement>(`.maplibregl-ctrl-${name}`)
      button?.setAttribute('aria-label', text)
      button?.setAttribute('title', text)
      return button
    }
    label('zoom-in', copy.zoomIn)
    label('zoom-out', copy.zoomOut)
    if (label('geolocate', copy.findMyLocation)?.disabled)
      label('geolocate', copy.locationUnavailable)
  }, [copy, locationFailed, mapNode, mapReady])

  // A shared link opens on its route; only a later pick flies there.
  const openedOnRouteRef = useRef(selectedId !== null)
  const framedRef = useRef<SpatialRoute | null>(null)
  const movedByHandRef = useRef(false)

  const jumpTo = useCallback((nextView: ViewState) => {
    const map = mapRef.current
    if (!map) return
    cameraSyncRef.current = true
    try {
      map.jumpTo({ center: [nextView.longitude, nextView.latitude], zoom: nextView.zoom })
    } catch {
      cameraSyncRef.current = false
    }
    window.setTimeout(() => {
      cameraSyncRef.current = false
    }, 0)
  }, [])

  useEffect(() => {
    const mapElement = mapNode.current
    if (!mapElement) return
    // Reset the map error whenever the map is explicitly retried.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setError(null)
    let map: MapLibreMap | null = null
    let mapResizeObserver: ResizeObserver | undefined
    let disposed = false
    // The list asks for the routes in view: it can do so while the map library still loads.
    // A shared link shows another area once its route is known.
    if (!viewRef.current.bounds && !openedOnRouteRef.current && mapElement.clientWidth)
      onViewChange({
        ...viewRef.current,
        bounds: boundsAround(viewRef.current, mapElement.clientWidth, mapElement.clientHeight),
      })
    loadMapLibre()
      .then((maplibregl) => {
        if (disposed || !mapNode.current) return
        setMapLibreWorker(maplibregl.setWorkerUrl)
        mapLibreRef.current = maplibregl
        let mapInstance: MapLibreMap
        try {
          mapInstance = new maplibregl.Map({
            container: mapNode.current,
            style: MAP_PROVIDER.style,
            center: [view.longitude, view.latitude],
            zoom: view.zoom,
            attributionControl: false,
            locale: {
              'GeolocateControl.FindMyLocation': copyRef.current.findMyLocation,
              'GeolocateControl.LocationNotAvailable': copyRef.current.locationUnavailable,
              'NavigationControl.ZoomIn': copyRef.current.zoomIn,
              'NavigationControl.ZoomOut': copyRef.current.zoomOut,
            },
            keyboard: true,
          })
        } catch {
          setError(copyRef.current.mapStartError)
          return
        }
        map = mapInstance
        mapRef.current = mapInstance
        if (typeof ResizeObserver !== 'undefined') {
          mapResizeObserver = new ResizeObserver(() => mapInstance.resize())
          mapResizeObserver.observe(mapElement)
        }
        mapInstance.addControl(
          new maplibregl.AttributionControl({ customAttribution: MAP_PROVIDER.attribution }),
          'bottom-left',
        )
        mapInstance.addControl(
          new maplibregl.NavigationControl({ showCompass: false }),
          'bottom-right',
        )
        // The list follows the map, so this shows the routes around the visitor.
        // A position a few minutes old is good enough for that, and some phones need time.
        const geolocate = new maplibregl.GeolocateControl({
          fitBoundsOptions: { maxZoom: 11 },
          positionOptions: { maximumAge: 300_000, timeout: 15_000 },
        })
        geolocate.on('error', () => setLocationFailed(true))
        mapInstance.on('movestart', (event) => {
          setLocationFailed(false)
          if (event?.originalEvent) movedByHandRef.current = true
        })
        mapInstance.addControl(geolocate, 'bottom-right')
        // Not `load`, which waits for every tile in view: the routes do not need them.
        mapInstance.on('style.load', () => {
          mapInstance.addSource(HEAT_SOURCE, {
            type: 'geojson',
            data: { type: 'FeatureCollection', features: [] },
          })
          mapInstance.addLayer({
            id: 'heat-cells',
            type: 'fill',
            source: HEAT_SOURCE,
            paint: {
              'fill-color': [
                'interpolate',
                ['linear'],
                ['get', 'count'],
                1,
                '#a6c8bd',
                4,
                '#efb84a',
                10,
                '#c95135',
              ],
              'fill-opacity': 0.55,
              'fill-outline-color': '#fff3d7',
            },
          })
          mapInstance.addSource(ROUTE_SOURCE, {
            type: 'geojson',
            data: { type: 'FeatureCollection', features: [] },
          })
          mapInstance.addLayer({
            id: 'browse-routes-halo',
            type: 'line',
            source: ROUTE_SOURCE,
            layout: ROUTE_LAYOUT,
            paint: ROUTE_HALO_PAINT,
          })
          mapInstance.addLayer({
            id: 'browse-routes',
            type: 'line',
            source: ROUTE_SOURCE,
            layout: ROUTE_LAYOUT,
            paint: ROUTE_LINE_PAINT,
          })
          mapInstance.addLayer({
            id: 'hovered-route',
            type: 'line',
            source: ROUTE_SOURCE,
            filter: ['==', ['get', 'routeId'], ''],
            paint: HOVER_PAINT,
          })
          mapInstance.addSource(SELECTED_SOURCE, {
            type: 'geojson',
            data: { type: 'FeatureCollection', features: [] },
          })
          mapInstance.addLayer({
            id: 'selected-route-halo',
            type: 'line',
            source: SELECTED_SOURCE,
            layout: { 'line-join': 'round', 'line-cap': 'round' },
            paint: { 'line-color': '#ffffff', 'line-width': 13, 'line-opacity': 0.95 },
          })
          // The selected route: solid red with white chevrons in the direction of travel.
          mapInstance.addLayer({
            id: 'selected-route-line',
            type: 'line',
            source: SELECTED_SOURCE,
            layout: { 'line-join': 'round', 'line-cap': 'round' },
            paint: { 'line-color': SELECTED_RED, 'line-width': 9, 'line-opacity': 1 },
          })
          addRouteIcons(mapInstance)
          mapInstance.addLayer({
            id: 'selected-route-arrows',
            type: 'symbol',
            source: SELECTED_SOURCE,
            layout: {
              'symbol-placement': 'line',
              'symbol-spacing': 56,
              'icon-image': 'route-arrow',
              'icon-allow-overlap': true,
              'icon-ignore-placement': true,
              'icon-rotation-alignment': 'map',
            },
          })
          mapInstance.addSource(ENDS_SOURCE, {
            type: 'geojson',
            data: { type: 'FeatureCollection', features: [] },
          })
          mapInstance.addLayer({
            id: 'selected-route-start',
            type: 'symbol',
            source: ENDS_SOURCE,
            filter: ['==', ['get', 'end'], 'start'],
            layout: {
              'icon-image': 'route-start',
              'icon-allow-overlap': true,
              'icon-ignore-placement': true,
              'icon-offset': ['get', 'shift'],
            },
          })
          mapInstance.addLayer({
            id: 'selected-route-finish',
            type: 'symbol',
            source: ENDS_SOURCE,
            filter: ['==', ['get', 'end'], 'finish'],
            layout: {
              'icon-image': 'route-finish',
              'icon-allow-overlap': true,
              'icon-ignore-placement': true,
              'icon-offset': ['get', 'shift'],
            },
          })
          mapInstance.addSource(CURSOR_SOURCE, {
            type: 'geojson',
            data: { type: 'FeatureCollection', features: [] },
          })
          mapInstance.addLayer({
            id: 'profile-cursor',
            type: 'circle',
            source: CURSOR_SOURCE,
            paint: {
              'circle-radius': 7,
              'circle-color': SELECTED_RED,
              'circle-stroke-color': '#ffffff',
              'circle-stroke-width': 3,
            },
          })
          mapNode.current?.setAttribute('data-map-ready', 'true')
          mapNode.current?.setAttribute(
            'data-map-sources',
            'browse-heatmap,browse-routes,selected-route',
          )
          // The real camera first: a request made before it would use a guessed area.
          syncView()
          setMapReady(true)
          onReady(true)
        })
        // Single tiles fail all the time on a phone; only a base map that stays empty is worth
        // a message over the map, and it goes away with the next tile that loads.
        let failedTiles = 0
        mapInstance.on('data', (event) => {
          const { sourceId, tile } = event as { sourceId?: string; tile?: unknown }
          if (!tile || !failedTiles || !isBaseMap(sourceId)) return
          failedTiles = 0
          setError(null)
        })
        mapInstance.on('error', (event) => {
          const { sourceId } = event as { sourceId?: string }
          // A failing snapshot hands the routes back to the viewport API.
          if (sourceId === SNAPSHOT_SOURCE) {
            onSnapshotErrorRef.current()
            return
          }
          if (sourceId) {
            if (!isBaseMap(sourceId) || ++failedTiles < BASE_TILE_FAILURES) return
          }
          if (event.error) setError(copyRef.current.mapTilesError)
        })
        const syncView = () => {
          if (cameraSyncRef.current) {
            cameraSyncRef.current = false
            return
          }
          const center = mapInstance.getCenter()
          const bounds = mapInstance.getBounds()
          const nextView: ViewState = {
            longitude: center.lng,
            latitude: center.lat,
            zoom: mapInstance.getZoom(),
            bounds: [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()],
          }
          const previousView = viewRef.current
          if (
            previousView.longitude === nextView.longitude &&
            previousView.latitude === nextView.latitude &&
            previousView.zoom === nextView.zoom &&
            JSON.stringify(previousView.bounds) === JSON.stringify(nextView.bounds)
          )
            return
          onViewChange(nextView)
        }
        mapInstance.on('moveend', syncView)
        // Route lines are 1 to 3 px wide, so a pointer counts as on a route within a few
        // pixels of it; a finger gets a wider margin than a mouse.
        const routesNear = (point: { x: number; y: number }, radius: number) =>
          mapInstance.queryRenderedFeatures(
            [
              [point.x - radius, point.y - radius],
              [point.x + radius, point.y + radius],
            ],
            { layers: ROUTE_LAYERS.filter((layer) => mapInstance.getLayer(layer)) },
          )
        const routeIds = (
          features: {
            id?: unknown
            source?: string
            properties?: { routeId?: unknown } | null
          }[],
        ) =>
          [
            ...new Set(
              features.map((feature) =>
                feature.source === SNAPSHOT_SOURCE && snapshotRef.current
                  ? (snapshotRouteId(snapshotRef.current, feature.id) ?? '')
                  : String(feature.properties?.routeId ?? ''),
              ),
            ),
          ].filter(Boolean)
        mapInstance.on('click', (event) => {
          if (!mapInstance.getLayer('browse-routes')) return
          const coarse = (event.originalEvent as PointerEvent | undefined)?.pointerType === 'touch'
          const ids = routeIds(routesNear(event.point, coarse ? HIT_RADIUS_TOUCH : HIT_RADIUS))
          if (ids.length) {
            onRouteClick(ids)
          }
        })
        mapInstance.on('mousemove', (event) => {
          if (!mapInstance.getLayer('browse-routes')) return
          // The route right under the pointer wins over one merely nearby.
          const [id] = routeIds([
            ...routesNear(event.point, 2),
            ...routesNear(event.point, HIT_RADIUS),
          ])
          mapInstance.getCanvas().style.cursor = id ? 'pointer' : ''
          onHover(id || null)
        })
        mapInstance.on('mouseout', () => {
          mapInstance.getCanvas().style.cursor = ''
          onHover(null)
        })
      })
      .catch(() => setError(copyRef.current.mapStartError))
    return () => {
      disposed = true
      setMapReady(false)
      onReady(false)
      mapElement.setAttribute('data-map-ready', 'false')
      mapElement.removeAttribute('data-map-route-features')
      mapElement.removeAttribute('data-map-rendered-features')
      map?.remove()
      mapResizeObserver?.disconnect()
      mapRef.current = null
    }
    // The map is intentionally created once; state updates its sources below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mapRetry])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return
    // The snapshot draws the routes: clear what an earlier filtered view left, once
    // the snapshot's lines are on the map (until then the old lines stay).
    const data: ViewportResponse | null =
      mapData ??
      (snapshotFilter && snapshotDrawn
        ? { mode: 'routes', zoom: 0, cells: [], routes: [], truncated: false }
        : null)
    if (!data) return
    const heatSource = map.getSource(HEAT_SOURCE) as GeoJSONSource | undefined
    const routeSource = map.getSource(ROUTE_SOURCE) as GeoJSONSource | undefined
    const routeFeatures = data.routes.filter((route) => route.geometry)
    heatSource?.setData({
      type: 'FeatureCollection',
      features: data.cells
        .filter((cell) => cell.geometry)
        .map((cell) => ({
          type: 'Feature',
          properties: { count: cell.count },
          geometry: asGeoJSONGeometry(cell.geometry!),
        })),
    })
    routeSource?.setData({
      type: 'FeatureCollection',
      features: routeFeatures.map((route) => ({
        type: 'Feature',
        properties: {
          routeId: route.id,
          title: route.title,
          selected: route.id === selectedId,
          hovered: route.id === hoveredRouteId,
        },
        geometry: asGeoJSONGeometry(route.geometry!),
      })),
    })
    mapNode.current?.setAttribute('data-map-route-features', String(routeFeatures.length))
    map.once('idle', () => {
      const renderedFeatureCount = map.queryRenderedFeatures({ layers: ['browse-routes'] }).length
      mapNode.current?.setAttribute('data-map-rendered-features', String(renderedFeatureCount))
    })
    if (map.getLayer('heat-cells'))
      map.setLayoutProperty(
        'heat-cells',
        'visibility',
        data.mode === 'heatmap' ? 'visible' : 'none',
      )
    for (const layer of ['browse-routes-halo', 'browse-routes'])
      if (map.getLayer(layer))
        map.setLayoutProperty(layer, 'visibility', data.mode === 'routes' ? 'visible' : 'none')
    if (map.getLayer('hovered-route') && typeof map.setFilter === 'function')
      map.setFilter('hovered-route', ['==', ['get', 'routeId'], hoveredRouteId ?? ''])
    // mapNode is a stable DOM ref owned by the composition layer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hoveredRouteId, mapData, mapReady, selectedId, snapshotDrawn, snapshotFilter])

  // The snapshot's source and layers, added once it loads, under the hover and the
  // selected route. Filters only hide them (a hidden layer drops its tiles, which
  // come back from the HTTP cache when it shows again).
  useEffect(() => {
    const map = mapRef.current
    const maplibregl = mapLibreRef.current
    const mapElement = mapNode.current
    if (!map || !mapReady || !snapshot || !maplibregl) return
    let cancelled = false
    const countRoutes = () => setSnapshotRouteCount(snapshotRoutesInView(map))
    registerSnapshotProtocol(maplibregl)
      .then(() => {
        if (cancelled) return
        map.addSource(SNAPSHOT_SOURCE, { type: 'vector', url: `pmtiles://${snapshot.tilesUrl}` })
        const layer = {
          type: 'line',
          source: SNAPSHOT_SOURCE,
          'source-layer': SNAPSHOT_LAYER,
        } as const
        map.addLayer(
          { ...layer, id: 'snapshot-routes-halo', layout: ROUTE_LAYOUT, paint: ROUTE_HALO_PAINT },
          'hovered-route',
        )
        map.addLayer(
          { ...layer, id: 'snapshot-routes', layout: ROUTE_LAYOUT, paint: ROUTE_LINE_PAINT },
          'hovered-route',
        )
        map.addLayer(
          { ...layer, id: 'snapshot-hovered', filter: ['==', ['id'], -1], paint: HOVER_PAINT },
          'selected-route-halo',
        )
        map.on('idle', countRoutes)
        mapElement?.setAttribute('data-map-snapshot', snapshot.version)
        setSnapshotOnMap(snapshot)
      })
      .catch(() => {
        if (!cancelled) onSnapshotErrorRef.current()
      })
    return () => {
      cancelled = true
      setSnapshotOnMap(null)
      mapElement?.removeAttribute('data-map-snapshot')
      // The map itself may be gone already (a retry or unmount removes it).
      if (mapRef.current !== map) return
      map.off('idle', countRoutes)
      for (const layer of SNAPSHOT_LAYERS) if (map.getLayer(layer)) map.removeLayer(layer)
      if (map.getSource(SNAPSHOT_SOURCE)) map.removeSource(SNAPSHOT_SOURCE)
    }
    // mapNode is a stable DOM ref owned by the composition layer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mapReady, snapshot])

  // Switching to the API keeps the snapshot's lines until the API's arrive, as a
  // filter change keeps the old API lines.
  const snapshotVisible =
    snapshotShown && (snapshotFilter !== null || (routesLoading && mapData === null))
  useEffect(() => {
    const map = mapRef.current
    if (!map || !snapshotShown) return
    for (const layer of SNAPSHOT_LAYERS)
      if (map.getLayer(layer))
        map.setLayoutProperty(layer, 'visibility', snapshotVisible ? 'visible' : 'none')
    setSnapshotDrawn(false)
    if (!snapshotVisible) return
    // Not `idle`, which waits for the base map's tiles as well.
    const drawn = () => {
      if (!map.getSource(SNAPSHOT_SOURCE) || !map.isSourceLoaded(SNAPSHOT_SOURCE)) return
      map.off('render', drawn)
      setSnapshotDrawn(true)
      setSnapshotRouteCount(snapshotRoutesInView(map))
    }
    map.on('render', drawn)
    return () => {
      map.off('render', drawn)
    }
  }, [snapshotShown, snapshotVisible])
  useEffect(() => {
    const map = mapRef.current
    if (!map || !snapshotShown) return
    if (!snapshotFilter || typeof map.setFilter !== 'function') return
    map.setFilter('snapshot-routes-halo', snapshotFilter)
    map.setFilter('snapshot-routes', snapshotFilter)
    // A route the filters hide shows no hover, as with the API's lines.
    map.setFilter('snapshot-hovered', [
      'all',
      snapshotFilter,
      ['==', ['id'], (hoveredRouteId && snapshot?.featureIds.get(hoveredRouteId)) || -1],
    ])
  }, [hoveredRouteId, snapshot, snapshotFilter, snapshotShown])
  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return
    const source = map.getSource(SELECTED_SOURCE) as GeoJSONSource | undefined
    source?.setData({
      type: 'FeatureCollection',
      features: selected?.geometry
        ? [{ type: 'Feature', properties: {}, geometry: asGeoJSONGeometry(selected.geometry) }]
        : [],
    })
    const ends = routeEnds(selected?.geometry ?? null)
    ;(map.getSource(ENDS_SOURCE) as GeoJSONSource | undefined)?.setData({
      type: 'FeatureCollection',
      features: ends
        ? (['start', 'finish'] as const).map((end) => ({
            type: 'Feature' as const,
            // On a loop both ends meet: show the start and the finish side by side.
            properties: {
              end,
              shift: ends.loop ? (end === 'start' ? [-12, 0] : [12, 0]) : [0, 0],
            },
            geometry: {
              type: 'Point' as const,
              coordinates: end === 'start' ? ends.start : ends.finish,
            },
          }))
        : [],
    })
    if (framedRef.current !== selected) {
      framedRef.current = selected
      movedByHandRef.current = false
    }
    // A new sheet height frames the route again, unless the visitor looks at a part of it.
    if (selected?.geometry && !movedByHandRef.current) {
      const bounds = geometryBounds(selected.geometry)
      if (bounds) {
        const instant =
          openedOnRouteRef.current ||
          (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false)
        openedOnRouteRef.current = false
        const fitCenter = () => {
          if (typeof map.project !== 'function' || typeof map.getContainer !== 'function') return
          const point = map.project([
            (bounds[0][0] + bounds[1][0]) / 2,
            (bounds[0][1] + bounds[1][1]) / 2,
          ])
          const container = map.getContainer().getBoundingClientRect()
          mapNode.current?.setAttribute(
            'data-map-fit-center',
            JSON.stringify({
              x: point.x,
              y: point.y,
              width: container.width,
              height: container.height,
            }),
          )
        }
        map.fitBounds(bounds, {
          padding: routePadding(mobileSheetHeight),
          maxZoom: 13,
          duration: instant ? 0 : 600,
        })
        if (instant) fitCenter()
        else map.once('moveend', fitCenter)
      }
    }
    // mapNode is a stable DOM ref owned by the composition layer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mapReady, mobileSheetHeight, selected])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return
    const point =
      profileCursor === null ? null : pointAlong(selected?.geometry ?? null, profileCursor)
    ;(map.getSource(CURSOR_SOURCE) as GeoJSONSource | undefined)?.setData({
      type: 'FeatureCollection',
      features: point
        ? [{ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: point } }]
        : [],
    })
  }, [mapReady, profileCursor, selected])

  /** Frame a box (west, south, east, north), e.g. the routes of an opened thread. */
  const fitArea = useCallback(
    (bounds: [number, number, number, number]) => {
      const map = mapRef.current
      if (!map || typeof map.fitBounds !== 'function') return
      const mobile = window.innerWidth <= 700
      const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
      map.fitBounds(
        [
          [bounds[0], bounds[1]],
          [bounds[2], bounds[3]],
        ],
        {
          padding: mobile
            ? {
                top: 130,
                right: 24,
                bottom: Math.min(mobileSheetHeight, window.innerHeight * 0.5) + 24,
                left: 24,
              }
            : { top: 80, right: 80, bottom: 80, left: 80 },
          maxZoom: 14,
          duration: reducedMotion ? 0 : 600,
        },
      )
    },
    [mobileSheetHeight],
  )

  return {
    mapRef,
    mapError: error,
    locationFailed,
    jumpTo,
    fitArea,
    /** Routes the snapshot draws in the view, counted when the map settles. */
    snapshotRouteCount: snapshotFilter && snapshotShown ? snapshotRouteCount : null,
  }
}
