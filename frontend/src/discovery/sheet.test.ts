import { describe, expect, it } from 'vitest'

import { nextSheetPosition, sheetHeightCss, sheetHeightPx, snapSheet } from './sheet'

describe('phone sheet positions', () => {
  it('maps positions to heights', () => {
    expect(sheetHeightCss('collapsed')).toBe('84px')
    expect(sheetHeightCss('half')).toBe('50dvh')
    expect(sheetHeightCss('full')).toBe('82dvh')
    expect(sheetHeightPx('half', 800)).toBe(400)
    expect(sheetHeightPx('collapsed', 800)).toBe(84)
  })

  it('cycles through the positions', () => {
    expect(nextSheetPosition('collapsed')).toBe('half')
    expect(nextSheetPosition('half')).toBe('full')
    expect(nextSheetPosition('full')).toBe('collapsed')
  })

  it('settles a slow drag on the nearest position', () => {
    expect(snapSheet(120, 0, 800)).toBe('collapsed')
    expect(snapSheet(380, 0, 800)).toBe('half')
    expect(snapSheet(700, 0.1, 800)).toBe('full')
  })

  it('carries a flick on to the next position in its direction', () => {
    // Half is 400 px and full 656 px on an 800 px screen.
    expect(snapSheet(300, 1.2, 800)).toBe('half')
    expect(snapSheet(420, 1.2, 800)).toBe('full')
    expect(snapSheet(500, -1.2, 800)).toBe('half')
    expect(snapSheet(300, -1.2, 800)).toBe('collapsed')
    expect(snapSheet(700, 1.2, 800)).toBe('full')
    expect(snapSheet(60, -1.2, 800)).toBe('collapsed')
  })
})
