import { expect, it } from 'vitest'

import { formatMetres, hasElevation } from './RouteDetailParts'

it('tells a route without heights from one with a climb', () => {
  expect(hasElevation({ ascent_m: '630.00', descent_m: '0.00' })).toBe(true)
  // A ride straight down has no climb, and that is a fact worth showing.
  expect(hasElevation({ ascent_m: '0.00', descent_m: '410.00' })).toBe(true)
  expect(hasElevation({ ascent_m: '0.00', descent_m: '0.00' })).toBe(false)
  expect(hasElevation({ ascent_m: null, descent_m: null })).toBe(false)
  expect(formatMetres('1250.40', 'en')).toBe('1,250 m')
})
