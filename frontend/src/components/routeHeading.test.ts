import { describe, expect, it } from 'vitest'

import type { Route } from '../discovery/types'
import { routeHeading } from './RouteDetailParts'

function route(title: string, thread = 'Cesta kolem republiky'): Route {
  return {
    title,
    sources: [
      { posts: [{ author: 'rider', posted_at: '2020-04-10T10:00:00Z', thread_title: thread }] },
    ],
  } as unknown as Route
}

describe('routeHeading', () => {
  it('names a route by its thread, with the first post below', () => {
    for (const rest of ['rider · 2020-04-10', 'Route 1a2b3c4d']) {
      expect(routeHeading(route(`Cesta kolem republiky — ${rest}`), 'cs')).toEqual({
        name: 'Cesta kolem republiky',
        byline: 'rider · 10. 4. 2020',
      })
    }
  })

  it('keeps a dash that belongs to the thread', () => {
    const title = 'Alpy — léto — rider · 2020-04-10'
    expect(routeHeading(route(title, 'Alpy — léto'), 'cs').name).toBe('Alpy — léto')
  })
})
