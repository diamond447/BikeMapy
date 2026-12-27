/** Snap a viewport outward to the tile grid one zoom below, so small pans reuse a URL. */

export type Bounds = [west: number, south: number, east: number, north: number]

const MAX_LATITUDE = 85.05112878
/** The API rejects wider or taller viewports; keep the raw bounds then. */
const MAX_SPAN_DEGREES = 90

function clamp(value: number, minimum: number, maximum: number) {
  return Math.min(maximum, Math.max(minimum, value))
}

function tileX(longitude: number, scale: number) {
  return Math.floor(((longitude + 180) / 360) * scale)
}

function tileY(latitude: number, scale: number) {
  const radians = (clamp(latitude, -MAX_LATITUDE, MAX_LATITUDE) * Math.PI) / 180
  return Math.floor(((1 - Math.asinh(Math.tan(radians)) / Math.PI) / 2) * scale)
}

function tileLongitude(x: number, scale: number) {
  return (x / scale) * 360 - 180
}

function tileLatitude(y: number, scale: number) {
  return (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / scale))) * 180) / Math.PI
}

/** What a map of this size in pixels shows around a point: MapLibre's bounds, without the map. */
export function boundsAround(
  { longitude, latitude, zoom }: { longitude: number; latitude: number; zoom: number },
  width: number,
  height: number,
): Bounds {
  const world = 512 * 2 ** zoom
  const radians = (latitude * Math.PI) / 180
  const y = ((1 - Math.asinh(Math.tan(radians)) / Math.PI) / 2) * world
  const halfWidth = ((width / 2) * 360) / world
  return [
    longitude - halfWidth,
    tileLatitude(y + height / 2, world),
    longitude + halfWidth,
    tileLatitude(y - height / 2, world),
  ]
}

/** True when the view is wider or taller than the API serves (zoomed out too far). */
export function isZoomedOutTooFar(bounds: Bounds | null | undefined): boolean {
  if (!bounds) return false
  return bounds[2] - bounds[0] > MAX_SPAN_DEGREES || bounds[3] - bounds[1] > MAX_SPAN_DEGREES
}

/** Round a point to a grid of about a quarter tile, so nearby centres share a URL. */
export function snapPoint(longitude: number, latitude: number, zoom: number): string {
  const step = 360 / 2 ** clamp(Math.round(zoom) + 2, 0, 22)
  const round = (value: number) => (Math.round(value / step) * step).toFixed(4)
  return `${round(longitude)},${round(latitude)}`
}

export function snapToTileGrid(bounds: Bounds, zoom: number): Bounds {
  const west = clamp(bounds[0], -180, 180)
  const east = clamp(bounds[2], -180, 180)
  const south = clamp(bounds[1], -MAX_LATITUDE, MAX_LATITUDE)
  const north = clamp(bounds[3], -MAX_LATITUDE, MAX_LATITUDE)
  if (!(west < east && south < north)) return [west, south, east, north]
  const gridZoom = clamp(Math.round(zoom) + 1, 0, 22)
  const scale = 2 ** gridZoom
  const minimumX = clamp(tileX(west, scale), 0, scale - 1)
  const maximumX = clamp(tileX(east, scale), 0, scale - 1)
  const minimumY = clamp(tileY(north, scale), 0, scale - 1)
  const maximumY = clamp(tileY(south, scale), 0, scale - 1)
  const snapped: Bounds = [
    tileLongitude(minimumX, scale),
    tileLatitude(maximumY + 1, scale),
    tileLongitude(maximumX + 1, scale),
    tileLatitude(minimumY, scale),
  ]
  if (snapped[2] - snapped[0] > MAX_SPAN_DEGREES || snapped[3] - snapped[1] > MAX_SPAN_DEGREES)
    return [west, south, east, north]
  return snapped
}
