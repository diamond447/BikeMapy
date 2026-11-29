import { describe, expect, it } from 'vitest'

import { geometryBounds, geometryCoordinates, pointAlong, routeEnds } from './geometry'

const geometry = {
  type: 'LineString' as const,
  coordinates: [
    [16, 49],
    [16.2, 49.4],
    [16.8, 49.1],
  ],
}

describe('route geometry helpers', () => {
  it('walks nested route geometry and bounds', () => {
    expect(
      geometryCoordinates({
        type: 'MultiLineString',
        coordinates: [
          [
            [2, 3],
            [4, 5],
          ],
          [
            [-1, 8],
            [7, 0],
          ],
        ],
      }),
    ).toHaveLength(4)
    expect(geometryBounds(geometry)).toEqual([
      [16, 49],
      [16.8, 49.4],
    ])
    expect(geometryBounds(null)).toBeNull()
  })

  it('frames a single point and ignores malformed coordinates', () => {
    expect(geometryBounds({ type: 'Point', coordinates: [16.5, 49.2] })).toEqual([
      [16.5, 49.2],
      [16.5, 49.2],
    ])
    expect(
      geometryBounds({
        type: 'MultiLineString',
        coordinates: [
          [],
          [
            [16, 49],
            ['invalid', 50],
            [Number.NaN, 50],
          ],
          null,
        ],
      } as never),
    ).toEqual([
      [16, 49],
      [16, 49],
    ])
    expect(geometryBounds({ type: 'LineString', coordinates: [] })).toBeNull()
  })
})

describe('pointAlong and routeEnds', () => {
  const line = {
    type: 'LineString' as const,
    coordinates: [
      [16, 49],
      [16, 49.1],
      [16.1, 49.1],
    ],
  }

  it('walks the route by distance', () => {
    expect(pointAlong(line, 0)).toEqual([16, 49])
    expect(pointAlong(line, 1)).toEqual([16.1, 49.1])
    const middle = pointAlong(line, 0.3)!
    expect(middle[0]).toBe(16)
    expect(middle[1]).toBeGreaterThan(49)
    expect(middle[1]).toBeLessThan(49.1)
  })

  it('reports the ends and spots a loop', () => {
    expect(routeEnds(line)).toEqual({ start: [16, 49], finish: [16.1, 49.1], loop: false })
    const loop = { ...line, coordinates: [...line.coordinates, [16.0001, 49]] }
    expect(routeEnds(loop)?.loop).toBe(true)
    expect(routeEnds(null)).toBeNull()
  })
})
