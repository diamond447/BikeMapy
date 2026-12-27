import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  SNAPSHOT_REFRESH_MS,
  SNAPSHOT_SETTLE_MS,
  snapshotEnabled,
  snapshotFilter,
  snapshotPointerUrl,
  snapshotRouteId,
  useRouteSnapshot,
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

  describe('useRouteSnapshot', () => {
    const versionA = '0123456789abcdef'
    const versionB = 'fedcba9876543210'
    // Serves pointers in turn: a version, or null for a failed request.
    const serve = (versions: (string | null)[]) => {
      let index = 0
      return vi.fn(async (url: string) => {
        if (url.endsWith('/current.json')) {
          const version = versions[Math.min(index++, versions.length - 1)]
          if (!version) return { ok: false, status: 503, json: async () => ({}) }
          return {
            ok: true,
            status: 200,
            json: async () => ({
              version,
              tiles: `v/${version}/routes.pmtiles`,
              ids: `v/${version}/ids.json`,
            }),
          }
        }
        return { ok: true, status: 200, json: async () => [url.includes(versionB) ? 'b' : 'a'] }
      })
    }
    const flush = () => act(async () => {})
    afterEach(() => {
      vi.useRealTimers()
      vi.unstubAllGlobals()
    })

    it('picks up a newer snapshot and keeps the old one when a check fails', async () => {
      vi.useFakeTimers()
      const fetchMock = serve([versionA, versionA, null, versionB])
      vi.stubGlobal('fetch', fetchMock)
      const { result } = renderHook(() => useRouteSnapshot(true))
      await flush()
      const first = result.current.snapshot
      expect(first?.version).toBe(versionA)
      expect(result.current.settled).toBe(true)

      // The same version: ids.json is not fetched again, the object stays.
      await act(async () => vi.advanceTimersByTime(SNAPSHOT_REFRESH_MS))
      expect(result.current.snapshot).toBe(first)
      expect(fetchMock.mock.calls.filter(([url]) => url.endsWith('ids.json'))).toHaveLength(1)
      await act(async () => vi.advanceTimersByTime(SNAPSHOT_REFRESH_MS))
      expect(result.current.snapshot).toBe(first)
      await act(async () => vi.advanceTimersByTime(SNAPSHOT_REFRESH_MS))
      expect(result.current.snapshot?.version).toBe(versionB)
      expect(result.current.snapshot?.ids).toEqual(['b'])
    })

    it('lets the map ask the API when the snapshot is slow or fails', async () => {
      vi.useFakeTimers()
      vi.stubGlobal(
        'fetch',
        vi.fn(() => new Promise(() => {})),
      )
      const slow = renderHook(() => useRouteSnapshot(true))
      expect(slow.result.current.settled).toBe(false)
      await act(async () => vi.advanceTimersByTime(SNAPSHOT_SETTLE_MS))
      expect(slow.result.current.settled).toBe(true)
      expect(slow.result.current.snapshot).toBeNull()

      vi.stubGlobal('fetch', serve([null]))
      const failed = renderHook(() => useRouteSnapshot(true))
      await flush()
      expect(failed.result.current.settled).toBe(true)
      expect(renderHook(() => useRouteSnapshot(false)).result.current.settled).toBe(true)
    })
  })
})
