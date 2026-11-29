import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import type { GeoJSONSource, Map as MapLibreMap } from 'maplibre-gl'
import { MAP_PROVIDER } from '../mapProvider'
import { loadMapLibre } from '../mapLibreLoader'
import { setMapLibreWorker } from '../maplibreWorker'
import { geometryBounds } from './geometry'
import type { Geometry, ViewState, SpatialRoute, ViewportResponse } from './types'
import type { Copy } from '../i18n/types'

const ROUTE_SOURCE = 'browse-routes'
const HEAT_SOURCE = 'browse-heatmap'
// Pixels around the pointer (mouse, finger) that still count as being on a route line.
const HIT_RADIUS = 8
const HIT_RADIUS_TOUCH = 12
const SELECTED_SOURCE = 'selected-route'

type GeoJSONSourceData = Exclude<Parameters<GeoJSONSource['setData']>[0], string>
type GeoJSONFeature = Extract<GeoJSONSourceData, { type: 'FeatureCollection' }>['features'][number]
type GeoJSONGeometry = NonNullable<GeoJSONFeature['geometry']>

const asGeoJSONGeometry = (geometry: Geometry): GeoJSONGeometry =>
  geometry as unknown as GeoJSONGeometry

type MapStageOptions = {
  mapNode: RefObject<HTMLDivElement | null>
  view: ViewState
  mapData: ViewportResponse | null
  selected: SpatialRoute | null
  selectedId: string | null
  hoveredRouteId: string | null
  panelOpen: boolean
  mobilePanelHeight: number | null
  mobileDetailHeight: number | null
  mapRetry: number
  copy: Pick<Copy, 'mapStartError' | 'mapTilesError'>
  onViewChange: (view: ViewState) => void
  onRouteClick: (ids: string[]) => void
  onHover: (id: string | null) => void
  onReady: (ready: boolean) => void
}

export function useMapStage({
  mapNode,
  view,
  mapData,
  selected,
  selectedId,
  hoveredRouteId,
  panelOpen,
  mobilePanelHeight,
  mobileDetailHeight,
  mapRetry,
  copy,
  onViewChange,
  onRouteClick,
  onHover,
  onReady,
}: MapStageOptions) {
  const [mapReady, setMapReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const mapRef = useRef<MapLibreMap | null>(null)
  const cameraSyncRef = useRef(false)
  const copyRef = useRef(copy)
  const viewRef = useRef(view)
  useEffect(() => {
    copyRef.current = copy
    viewRef.current = view
  }, [copy, view])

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
    loadMapLibre()
      .then(async (maplibregl) => {
        if (disposed || !mapNode.current) return
        if (disposed || !mapNode.current) return
        setMapLibreWorker(maplibregl.setWorkerUrl)
        let mapInstance: MapLibreMap
        try {
          mapInstance = new maplibregl.Map({
            container: mapNode.current,
            style: MAP_PROVIDER.style,
            center: [view.longitude, view.latitude],
            zoom: view.zoom,
            attributionControl: false,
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
        mapInstance.on('load', () => {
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
          // Every route is a solid line with a light casing that keeps neighbours apart.
          // Lines are widest zoomed out, where a thin line would vanish into the map, and
          // narrow as the map zooms in and the base map needs the room.
          mapInstance.addLayer({
            id: 'browse-routes-halo',
            type: 'line',
            source: ROUTE_SOURCE,
            layout: { 'line-join': 'round', 'line-cap': 'round' },
            paint: {
              'line-color': '#fff8e6',
              'line-width': ['interpolate', ['linear'], ['zoom'], 5, 7.5, 8, 6.5, 11, 5, 14, 6],
              'line-opacity': 0.9,
            },
          })
          mapInstance.addLayer({
            id: 'browse-routes',
            type: 'line',
            source: ROUTE_SOURCE,
            layout: { 'line-join': 'round', 'line-cap': 'round' },
            paint: {
              // Dark blue stands out on the green and beige OSM map and stays apart
              // from the red selected route and the yellow hover.
              'line-color': '#1f3a93',
              'line-width': ['interpolate', ['linear'], ['zoom'], 5, 4.5, 8, 4, 11, 2.8, 14, 3.6],
              'line-opacity': 0.95,
            },
          })
          mapInstance.addLayer({
            id: 'hovered-route',
            type: 'line',
            source: ROUTE_SOURCE,
            filter: ['==', ['get', 'routeId'], ''],
            paint: {
              'line-color': '#e4d866',
              // Wider than any route line at every zoom, so the hover always shows.
              'line-width': ['interpolate', ['linear'], ['zoom'], 5, 7, 8, 6.5, 11, 5.5, 14, 7],
              'line-opacity': 0.9,
            },
          })
          mapInstance.addSource(SELECTED_SOURCE, {
            type: 'geojson',
            data: { type: 'FeatureCollection', features: [] },
          })
          mapInstance.addLayer({
            id: 'selected-route-halo',
            type: 'line',
            source: SELECTED_SOURCE,
            paint: { 'line-color': '#fff8e6', 'line-width': 9, 'line-opacity': 0.94 },
          })
          mapInstance.addLayer({
            id: 'selected-route-line',
            type: 'line',
            source: SELECTED_SOURCE,
            paint: {
              'line-color': '#d34d32',
              'line-width': 5,
              'line-opacity': 1,
              'line-dasharray': [1.2, 0.8],
            },
          })
          mapNode.current?.setAttribute('data-map-ready', 'true')
          mapNode.current?.setAttribute(
            'data-map-sources',
            'browse-heatmap,browse-routes,selected-route',
          )
          setMapReady(true)
          onReady(true)
        })
        mapInstance.on('error', (event) => {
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
        mapInstance.on('load', syncView)
        mapInstance.on('moveend', syncView)
        // Route lines are 1 to 3 px wide, so a pointer counts as on a route within a few
        // pixels of it; a finger gets a wider margin than a mouse.
        const routesNear = (point: { x: number; y: number }, radius: number) =>
          mapInstance.queryRenderedFeatures(
            [
              [point.x - radius, point.y - radius],
              [point.x + radius, point.y + radius],
            ],
            { layers: ['browse-routes'] },
          )
        const routeIds = (features: { properties?: { routeId?: unknown } | null }[]) =>
          [...new Set(features.map((feature) => String(feature.properties?.routeId ?? '')))].filter(
            Boolean,
          )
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
    if (!map || !mapReady || !mapData) return
    const data = mapData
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
  }, [hoveredRouteId, mapData, mapReady, selectedId])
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
    if (selected?.geometry) {
      const bounds = geometryBounds(selected.geometry)
      if (bounds) {
        const mobile = window.innerWidth <= 700
        const reducedMotion =
          window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
        const mobileSheetHeight = mobilePanelHeight ?? (panelOpen ? window.innerHeight * 0.67 : 42)
        const mobileDetailOffset = mobileDetailHeight ?? 150
        const padding = mobile
          ? {
              top: 80,
              right: 24,
              bottom: mobileSheetHeight + mobileDetailOffset + 24,
              left: 24,
            }
          : { top: 120, right: 90, bottom: 100, left: 90 }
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
          padding,
          maxZoom: 13,
          duration: reducedMotion ? 0 : 600,
        })
        if (reducedMotion) fitCenter()
        else map.once('moveend', fitCenter)
      }
    }
    // mapNode is a stable DOM ref owned by the composition layer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mapReady, mobileDetailHeight, mobilePanelHeight, panelOpen, selected])

  return { mapRef, mapError: error, jumpTo }
}
