import { describe, expect, it } from 'vitest'

import {
  snapshotEnabled,
  snapshotFilter,
  snapshotPointerUrl,
  snapshotRouteId,
  type RouteSnapshot,
} from './routeSnapshot'
import { DEFAULT_FILTERS } from './state'

describe('route snapshot', () => {
  it('turns the distance and ascent ranges into a map filter', () => {
    expect(snapshotFilter(DEFAULT_FILTERS)).toEqual(['all'])
    expect(
      snapshotFilter({
        ...DEFAULT_FILTERS,
        min_distance_m: '5000',
        max_distance_m: '80000.5',
        min_ascent_m: '0',
        max_ascent_m: '900',
      }),
    ).toEqual([
      'all',
      ['has', 'd'],
      ['>=', ['get', 'd'], 5000],
      ['has', 'd'],
      ['<=', ['get', 'd'], 80000.5],
      ['has', 'a'],
      ['>=', ['get', 'a'], 0],
      ['has', 'a'],
      ['<=', ['get', 'a'], 900],
    ])
  })

  it.each([
    ['search', { search: 'ridge' }],
    ['author', { author: 'someone' }],
    ['year', { year: '2024' }],
    ['category', { category: 'gravel' }],
    ['a value the API refuses', { min_distance_m: '5e3' }],
    ['a negative value', { max_ascent_m: '-1' }],
  ])('leaves %s to the API', (_, filters) => {
    expect(snapshotFilter({ ...DEFAULT_FILTERS, ...filters })).toBeNull()
  })

  it('maps feature ids to routes and is on unless switched off', () => {
    const snapshot = { ids: ['a', 'b'] } as RouteSnapshot
    expect(snapshotRouteId(snapshot, 1)).toBe('a')
    expect(snapshotRouteId(snapshot, 2)).toBe('b')
    expect(snapshotRouteId(snapshot, 3)).toBeNull()
    expect(snapshotRouteId(snapshot, '1')).toBeNull()
    expect(snapshotEnabled('')).toBe(true)
    expect(snapshotEnabled('true')).toBe(true)
    expect(snapshotEnabled(' FALSE ')).toBe(false)
    expect(snapshotPointerUrl('https://api.example.com')).toBe(
      'https://api.example.com/snapshot/current.json',
    )
  })
})
