import { useEffect, useState } from 'react'

export type Place = { name: string; latitude: number; longitude: number }

const MAX_SUGGESTIONS = 3
// About 29 km across: rides that start in the town or pass it.
const HALF_HEIGHT_DEGREES = 0.13
const HALF_WIDTH_DEGREES = 0.2

/** "Žďár nad Sázavou" and "zdar nad sazavou" are the same search. */
const normalize = (text: string) => text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase()

export function parsePlaces(csv: string): Place[] {
  return csv
    .trim()
    .split('\n')
    .map((line) => {
      const [name, latitude, longitude] = line.split(',')
      return { name, latitude: Number(latitude), longitude: Number(longitude) }
    })
}

/** Towns whose name starts with the search: the exact name first, then the biggest. */
export function matchPlaces(places: Place[], search: string): Place[] {
  const wanted = normalize(search.trim())
  if (wanted.length < 2) return []
  const matches = places.filter((place) => normalize(place.name).startsWith(wanted))
  const exact = matches.filter((place) => normalize(place.name) === wanted)
  return [...new Set([...exact, ...matches])].slice(0, MAX_SUGGESTIONS)
}

export const isPlaceName = (place: Place, search: string) =>
  normalize(place.name) === normalize(search.trim())

export function placeArea({ latitude, longitude }: Place): [number, number, number, number] {
  return [
    longitude - HALF_WIDTH_DEGREES,
    latitude - HALF_HEIGHT_DEGREES,
    longitude + HALF_WIDTH_DEGREES,
    latitude + HALF_HEIGHT_DEGREES,
  ]
}

/** Towns for the typed text; the list of them loads with the first use of the search. */
export function usePlaces(search: string, active: boolean): Place[] {
  const [places, setPlaces] = useState<Place[]>([])
  const wanted = active && places.length === 0
  useEffect(() => {
    if (!wanted) return
    let current = true
    import('./places.csv?raw')
      .then((file) => current && setPlaces(parsePlaces(file.default)))
      // Only an offer: the text search works without it.
      .catch(() => undefined)
    return () => {
      current = false
    }
  }, [wanted])
  return active ? matchPlaces(places, search) : []
}
