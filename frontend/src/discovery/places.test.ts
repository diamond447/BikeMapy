import { describe, expect, it } from 'vitest'

import { isPlaceName, matchPlaces, parsePlaces, placeArea } from './places'
import csv from './places.csv?raw'

const places = parsePlaces(csv)
const names = (search: string) => matchPlaces(places, search).map(({ name }) => name)

describe('places', () => {
  it('finds towns without accents, the exact name first and then the biggest', () => {
    expect(names('beroun')[0]).toBe('Beroun')
    expect(names('  ZDAR nad s')).toEqual(['Žďár nad Sázavou'])
    expect(names('praha')[0]).toBe('Praha')
    expect(names('nove mesto')).toEqual([
      'Nové Město',
      'Nové Mesto nad Váhom',
      'Nové Město nad Metují',
    ])
    expect(names('nove mesto na m')).toEqual(['Nové Město na Moravě'])
    expect(names('b')).toEqual([])
    expect(names('dorty z Brna')).toEqual([])
  })

  it('knows a whole name from a started one', () => {
    const [beroun] = matchPlaces(places, 'beroun')
    expect(isPlaceName(beroun, 'Beroun ')).toBe(true)
    expect(isPlaceName(beroun, 'Bero')).toBe(false)
  })

  it('has usable coordinates for every town', () => {
    expect(places.length).toBeGreaterThan(5000)
    for (const { name, latitude, longitude } of places) {
      expect(name).not.toBe('')
      expect(latitude > 47 && latitude < 52 && longitude > 11 && longitude < 23).toBe(true)
    }
    const [west, south, east, north] = placeArea({ name: 'x', latitude: 50, longitude: 14 })
    expect([west, south, east, north]).toEqual([13.8, 49.87, 14.2, 50.13])
  })
})
