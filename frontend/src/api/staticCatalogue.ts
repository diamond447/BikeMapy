/**
 * The public API answered in the browser, from the static files that
 * backend/apps/catalogue/static_catalogue.py writes. It stands in for `fetch` under the
 * API client, so the rest of the app asks the same questions as before and no server
 * answers them: the index (every route, one compressed download) does the filtering,
 * grouping and search, and a route's detail is one more static file.
 */
import { fetchWithTimeout } from './timeout'
import type { components } from './generated/schema'

type Summary = components['schemas']['RouteSummary']
type ThreadGroup = components['schemas']['RouteThreadGroup']
type Position = [longitude: number, latitude: number]
type Box = [west: number, south: number, east: number, north: number]
type Row = [
  id: string,
  slug: string,
  title: string,
  distance: string | null,
  ascent: string | null,
  descent: string | null,
  loop: string,
  sourceStatus: string,
  reviewed: 0 | 1,
  created: string,
  updated: string,
  thread: number,
  categories: Summary['categories'],
  sources: [string, string, string, string | null, string | null, Post[]][],
  line: string,
  file: string,
]
type Post = [url: string, thread: number, author: number, posted: string | null]
type Thread = [id: number | null, title: string, url: string]
type Index = { format: number; threads: Thread[]; people: (string | null)[]; routes: Row[] }

export type Entry = {
  summary: Summary
  /** The thread the route is grouped under, or null. */
  thread: { id: number; title: string; url: string } | null
  line: Position[]
  box: Box | null
  /** Title, threads and authors, folded for search. */
  text: string
  authors: string[]
  years: number[]
  file: string
}

const FORMAT = 1
const LINE_PRECISION = 1000

/** Words in lower case without diacritics, each after one space: "sumava" finds "Šumava". */
export function fold(text: string): string {
  const plain = text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase()
  return ` ${plain.replace(/[^\p{L}\p{N}]+/gu, ' ').trim()}`
}

/** Google's encoded polyline (latitude first), as PostGIS writes it. */
export function decodeLine(encoded: string): Position[] {
  const line: Position[] = []
  let at = 0
  let latitude = 0
  let longitude = 0
  const next = () => {
    let value = 0
    let shift = 0
    let byte: number
    do {
      byte = encoded.charCodeAt(at++) - 63
      value |= (byte & 31) << shift
      shift += 5
    } while (byte >= 32)
    return value & 1 ? ~(value >> 1) : value >> 1
  }
  while (at < encoded.length) {
    latitude += next()
    longitude += next()
    line.push([longitude / LINE_PRECISION, latitude / LINE_PRECISION])
  }
  return line
}

// `posted_at__year` in the API is the calendar year in Prague.
const pragueYear = new Intl.DateTimeFormat('en', { timeZone: 'Europe/Prague', year: 'numeric' })

export function readIndex(index: Index): Entry[] {
  if (index.format !== FORMAT) throw new Error('unexpected catalogue format')
  const threadOf = (place: number) => index.threads[place]
  return index.routes.map((row) => {
    const threads = new Set<string>()
    const authors = new Set<string>()
    const years = new Set<number>()
    const sources = row[13].map(([mapy_url, title, status, checked, success, posts]) => ({
      mapy_url,
      title,
      status,
      last_checked_at: checked,
      last_successful_check_at: success,
      posts: posts.map(([url, thread, person, posted_at]) => {
        const [, thread_title, thread_url] = threadOf(thread)
        const author = index.people[person]
        threads.add(thread_title)
        if (author) authors.add(author)
        if (posted_at) years.add(Number(pragueYear.format(new Date(posted_at))))
        return { url, thread_title, thread_url, author, posted_at }
      }),
    }))
    const line = decodeLine(row[14])
    const thread = row[11] >= 0 ? threadOf(row[11]) : null
    return {
      summary: {
        id: row[0],
        slug: row[1],
        title: row[2],
        categories: row[12],
        distance_m: row[3],
        ascent_m: row[4],
        descent_m: row[5],
        loop_status: row[6],
        source_status: row[7],
        sources,
        reviewed: Boolean(row[8]),
        created_at: row[9],
        updated_at: row[10],
      } as Summary,
      thread: thread ? { id: thread[0] ?? 0, title: thread[1], url: thread[2] } : null,
      line,
      box: boxOf(line),
      text: fold([row[2], ...threads, ...authors].join('\n')),
      authors: [...authors].map((author) => author.toUpperCase()),
      years: [...years],
      file: row[15],
    }
  })
}

function boxOf(line: Position[]): Box | null {
  if (!line.length) return null
  const box: Box = [Infinity, Infinity, -Infinity, -Infinity]
  for (const [x, y] of line) {
    box[0] = Math.min(box[0], x)
    box[1] = Math.min(box[1], y)
    box[2] = Math.max(box[2], x)
    box[3] = Math.max(box[3], y)
  }
  return box
}

/** Whether a line crosses a box (Liang-Barsky, segment by segment). */
export function lineCrosses(line: Position[], [west, south, east, north]: Box): boolean {
  if (line.length === 1) {
    const [x, y] = line[0]
    return x >= west && x <= east && y >= south && y <= north
  }
  return line.some((end, index) => {
    if (!index) return false
    const [x, y] = line[index - 1]
    const dx = end[0] - x
    const dy = end[1] - y
    let enter = 0
    let leave = 1
    for (const [direction, room] of [
      [-dx, x - west],
      [dx, east - x],
      [-dy, y - south],
      [dy, north - y],
    ]) {
      if (direction === 0) {
        if (room < 0) return false
      } else if (direction < 0) enter = Math.max(enter, room / direction)
      else leave = Math.min(leave, room / direction)
    }
    return enter <= leave
  })
}

/** Planar distance in degrees, which only ranks routes, as the API's does. */
export function distanceTo(line: Position[], [px, py]: Position): number {
  let nearest = Infinity
  line.forEach(([x, y], index) => {
    const [fromX, fromY] = line[Math.max(0, index - 1)]
    const dx = x - fromX
    const dy = y - fromY
    const length = dx * dx + dy * dy
    const along = length
      ? Math.min(1, Math.max(0, ((px - fromX) * dx + (py - fromY) * dy) / length))
      : 0
    nearest = Math.min(nearest, Math.hypot(px - fromX - along * dx, py - fromY - along * dy))
  })
  return nearest
}

class BadRequest extends Error {}

function decimal(raw: string, name: string): number {
  const value = Number(raw)
  if (!raw.trim() || !Number.isFinite(value))
    throw new BadRequest(`${name} must be a decimal number`)
  return value
}

const RANGES = [
  ['min_distance_m', 'distance_m', 1],
  ['max_distance_m', 'distance_m', -1],
  ['min_ascent_m', 'ascent_m', 1],
  ['max_ascent_m', 'ascent_m', -1],
] as const

export function filterEntries(entries: Entry[], query: URLSearchParams): Entry[] {
  const tests: ((entry: Entry) => boolean)[] = []
  const text = (name: string) => query.get(name)?.trim() ?? ''
  // Each word has to begin a word of the text: "les" must not find "singlespeed".
  const words = fold(text('search'))
    .split(/(?= )/)
    .filter((word) => word.trim())
  if (text('search'))
    tests.push(({ text: haystack }) => words.length > 0 && words.every((w) => haystack.includes(w)))
  const author = text('author').toUpperCase()
  if (author) tests.push((entry) => entry.authors.includes(author))
  if (text('year')) {
    const year = decimal(text('year'), 'year')
    if (year < 1990 || year > 2100) throw new BadRequest('year must be between 1990 and 2100')
    tests.push((entry) => entry.years.includes(year))
  }
  const category = text('category')
  if (category)
    tests.push(({ summary }) => summary.categories.some(({ slug }) => slug === category))
  for (const [name, key, sign] of RANGES) {
    if (!query.get(name)) continue
    const bound = decimal(query.get(name)!, name)
    tests.push(({ summary }) => {
      const value = summary[key]
      return value != null && (Number(value) - bound) * sign >= 0
    })
  }
  if (text('thread')) {
    const thread = decimal(text('thread'), 'thread')
    tests.push((entry) => entry.thread?.id === thread)
  }
  const sides = ['west', 'south', 'east', 'north']
  if (sides.every((side) => query.get(side))) {
    const box = sides.map((side) => decimal(query.get(side)!, side)) as Box
    tests.push(
      ({ box: own, line }) =>
        own !== null &&
        own[0] <= box[2] &&
        own[2] >= box[0] &&
        own[1] <= box[3] &&
        own[3] >= box[1] &&
        lineCrosses(line, box),
    )
  }
  return entries.filter((entry) => tests.every((test) => test(entry)))
}

function nearPoint(query: URLSearchParams): Position | null {
  const raw = query.get('near')?.trim()
  if (!raw) return null
  const point = raw.split(',').map((part) => decimal(part, 'near'))
  if (point.length !== 2) throw new BadRequest("near must be 'longitude,latitude'")
  return point as Position
}

function page<T>(items: T[], query: URLSearchParams, path: string) {
  const size = Math.min(100, Math.max(1, Number(query.get('page_size')) || 20))
  const number = Math.max(1, Number(query.get('page')) || 1)
  const link = (to: number) => {
    const next = new URLSearchParams(query)
    next.set('page', String(to))
    return `${path}?${next}`
  }
  return {
    count: items.length,
    next: number * size < items.length ? link(number + 1) : null,
    previous: number > 1 ? link(number - 1) : null,
    results: items.slice((number - 1) * size, number * size),
  }
}

export function threadGroups(entries: Entry[], near: Position | null): ThreadGroup[] {
  const groups = new Map<number, Entry[]>()
  // The API's tie break: groups in order of their first route id.
  for (const entry of [...entries].sort((a, b) => (a.summary.id < b.summary.id ? -1 : 1))) {
    if (!entry.thread) continue
    const members = groups.get(entry.thread.id)
    if (members) members.push(entry)
    else groups.set(entry.thread.id, [entry])
  }
  return [...groups.values()]
    .map((members) => {
      const distances = members
        .map(({ summary }) => summary.distance_m)
        .filter((value) => value != null)
        .sort((a, b) => Number(a) - Number(b))
      const boxes = members.flatMap(({ box }) => (box ? [box] : []))
      return {
        rank: near
          ? Math.min(...members.map(({ line }) => distanceTo(line, near)))
          : -Math.max(...members.map(({ summary }) => Date.parse(summary.updated_at))),
        group: {
          thread: members[0].thread!,
          route_count: members.length,
          min_distance_m: distances[0] ?? null,
          max_distance_m: distances.at(-1) ?? null,
          bounds: boxes.length
            ? [
                Math.min(...boxes.map((box) => box[0])),
                Math.min(...boxes.map((box) => box[1])),
                Math.max(...boxes.map((box) => box[2])),
                Math.max(...boxes.map((box) => box[3])),
              ]
            : null,
          route: members.length === 1 ? members[0].summary : null,
        } as ThreadGroup,
      }
    })
    .sort((a, b) => a.rank - b.rank || 0)
    .map(({ group }) => group)
}

/** The answer to one API request, or undefined when the static files hold none. */
export function answer(entries: Entry[], url: URL): unknown {
  const query = url.searchParams
  const found = () => filterEntries(entries, query)
  if (url.pathname === '/api/v1/routes/') {
    const near = nearPoint(query)
    const routes = found()
    if (near && !query.get('search')?.trim()) {
      const distances = new Map(routes.map((entry) => [entry, distanceTo(entry.line, near)]))
      routes.sort((a, b) => distances.get(a)! - distances.get(b)! || 0)
    }
    return page(
      routes.map(({ summary }) => summary),
      query,
      url.pathname,
    )
  }
  if (url.pathname === '/api/v1/routes/threads/') {
    const routes = found()
    const groups = threadGroups(routes, nearPoint(query))
    return {
      ...page(groups, query, url.pathname),
      route_count: groups.reduce((sum, group) => sum + group.route_count, 0),
    }
  }
  if (url.pathname === '/api/v1/routes/viewport/') {
    // Coarse lines: enough while the map tiles load, or when they fail.
    return {
      mode: 'routes',
      zoom: Number(query.get('zoom')) || 0,
      cells: [],
      routes: found().map(({ summary, line }) => ({
        id: summary.id,
        slug: summary.slug,
        title: summary.title,
        geometry: { type: 'LineString', coordinates: line },
      })),
      truncated: false,
    }
  }
  return undefined
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })

async function load<T>(url: string): Promise<T> {
  const response = await fetchWithTimeout(url)
  if (!response.ok) throw new Error(`${url}: ${response.status}`)
  return (await response.json()) as T
}

type RouteFile = {
  route: components['schemas']['Route']
  geometry: components['schemas']['SpatialRoute']['geometry']
}

/** Every route of the catalogue under `base`. */
async function loadCatalogue(base: string): Promise<Entry[]> {
  const { index } = await load<{ index: string }>(new URL('current.json', base).href)
  return readIndex(await load<Index>(new URL(index, base).href))
}

/** A `fetch` for the API client that reads the static files under `base`. */
export function createStaticFetch(base: string) {
  let entries: Promise<Entry[]> | null = null
  const files = new Map<string, Promise<RouteFile>>()

  const catalogue = () => {
    entries ??= loadCatalogue(base).catch((error: unknown) => {
      // The next request tries again, as a retry button expects.
      entries = null
      throw error
    })
    return entries
  }
  const routeFile = (name: string) => {
    let file = files.get(name)
    if (!file) {
      file = load<RouteFile>(new URL(`r/${name}.json`, base).href)
      file.catch(() => files.delete(name))
      files.set(name, file)
    }
    return file
  }

  /** The route's file, or null when the catalogue has no such route. */
  const openRoute = async (index: Promise<Entry[]>, id: string): Promise<RouteFile | null> => {
    const named = (from: Entry[]) => from.find(({ summary }) => summary.id === id)?.file
    const name = named(await index)
    let failure: unknown
    try {
      if (name) return await routeFile(`${id}.${name}`)
    } catch (error) {
      failure = error
    }
    // A page left open for days still has the index of its first visit: publishing
    // removes the files that only that one names, and the map already draws new routes.
    // The detail and the line fail together; the first of them drops the old index.
    if (entries === index) entries = null
    const current = named(await catalogue())
    if (!current) return null
    if (current === name) throw failure
    return routeFile(`${id}.${current}`)
  }

  return async (request: Request): Promise<Response> => {
    const url = new URL(request.url)
    const index = catalogue()
    const all = await index
    request.signal.throwIfAborted()
    const single = /^\/api\/v1\/routes\/([0-9a-f-]{36})\/(geometry\/)?$/i.exec(url.pathname)
    if (single) {
      const file = await openRoute(index, single[1].toLowerCase())
      if (!file) return json({ detail: 'Not found.' }, 404)
      const { route, geometry } = file
      request.signal.throwIfAborted()
      if (single[2]) return json({ id: route.id, slug: route.slug, title: route.title, geometry })
      return json({
        ...route,
        gpx_download_url: route.gpx_download_url
          ? new URL(route.gpx_download_url, base).href
          : null,
      })
    }
    try {
      const body = answer(all, url)
      return body === undefined ? json({ detail: 'Not found.' }, 404) : json(body)
    } catch (error) {
      if (error instanceof BadRequest) return json({ detail: error.message }, 400)
      throw error
    }
  }
}
