type MapLibreModule = typeof import('maplibre-gl')

let pending: Promise<void> | null = null

/** Teach MapLibre the pmtiles:// URLs of the route snapshot, once per page. */
export function registerSnapshotProtocol(maplibregl: MapLibreModule): Promise<void> {
  pending ??= import('pmtiles').then(
    ({ Protocol }) => {
      maplibregl.addProtocol('pmtiles', new Protocol().tile)
    },
    (error: unknown) => {
      pending = null
      throw error
    },
  )
  return pending
}
