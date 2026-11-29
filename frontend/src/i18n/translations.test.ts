import { describe, expect, it } from 'vitest'

import { translations } from './translations'

describe('translations', () => {
  it('has the same keys in every language', () => {
    expect(Object.keys(translations.cs).sort()).toEqual(Object.keys(translations.en).sort())
  })

  it.each(['en', 'cs'] as const)('formats every dynamic %s string', (language) => {
    for (const [key, value] of Object.entries(translations[language])) {
      if (typeof value !== 'function') continue
      const fn = value as (...args: unknown[]) => unknown
      for (const args of [
        [1, 2],
        [3, 4],
        [5, 9],
        ['Jana', '1. 1. 2020'],
        ['Jana', ''],
      ]) {
        expect(typeof fn(...args), key).toBe('string')
      }
    }
  })
})
