import type { Geometry } from './types'

export function geometryCoordinates(geometry: Geometry | null): number[][] {
  if (!geometry) return []
  const walk = (value: unknown): number[][] => {
    if (!Array.isArray(value)) return []
    if (value.length >= 2 && typeof value[0] === 'number' && typeof value[1] === 'number')
      return [[value[0], value[1]]]
    return value.flatMap(walk)
  }
  return walk(geometry.coordinates)
}

export function geometryBounds(
  geometry: Geometry | null,
): [[number, number], [number, number]] | null {
  let west = Infinity
  let south = Infinity
  let east = -Infinity
  let north = -Infinity
  let found = false

  const visit = (value: unknown): void => {
    if (!Array.isArray(value)) return
    const longitude = value[0]
    const latitude = value[1]
    if (
      value.length >= 2 &&
      typeof longitude === 'number' &&
      Number.isFinite(longitude) &&
      typeof latitude === 'number' &&
      Number.isFinite(latitude)
    ) {
      found = true
      west = Math.min(west, longitude)
      south = Math.min(south, latitude)
      east = Math.max(east, longitude)
      north = Math.max(north, latitude)
      return
    }
    value.forEach(visit)
  }

  visit(geometry?.coordinates)
  return found
    ? [
        [west, south],
        [east, north],
      ]
    : null
}

function metresBetween([lng1, lat1]: number[], [lng2, lat2]: number[]): number {
  const radians = Math.PI / 180
  const x = (lng2 - lng1) * radians * Math.cos(((lat1 + lat2) / 2) * radians)
  const y = (lat2 - lat1) * radians
  return Math.hypot(x, y) * 6_371_008.8
}

/** The point a given share (0–1) of the way along a route, measured by distance. */
export function pointAlong(geometry: Geometry | null, fraction: number): [number, number] | null {
  const points = geometryCoordinates(geometry)
  if (!points.length) return null
  if (points.length === 1) return [points[0][0], points[0][1]]
  const cumulative = [0]
  for (let index = 1; index < points.length; index += 1)
    cumulative.push(cumulative[index - 1] + metresBetween(points[index - 1], points[index]))
  const target = Math.min(1, Math.max(0, fraction)) * cumulative[cumulative.length - 1]
  let index = 1
  while (index < points.length - 1 && cumulative[index] < target) index += 1
  const span = cumulative[index] - cumulative[index - 1] || 1
  const share = (target - cumulative[index - 1]) / span
  const [startLng, startLat] = points[index - 1]
  const [endLng, endLat] = points[index]
  return [startLng + (endLng - startLng) * share, startLat + (endLat - startLat) * share]
}

/** First and last point of a route, and whether they nearly meet (a loop). */
export function routeEnds(
  geometry: Geometry | null,
): { start: [number, number]; finish: [number, number]; loop: boolean } | null {
  const points = geometryCoordinates(geometry)
  if (points.length < 2) return null
  const start: [number, number] = [points[0][0], points[0][1]]
  const last = points[points.length - 1]
  const finish: [number, number] = [last[0], last[1]]
  return { start, finish, loop: metresBetween(start, finish) < 300 }
}
