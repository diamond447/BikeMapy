import { routeUrl } from '../src/siteMetadata'

export type PublicRoute = {
  id: string
  slug: string
  title: string
  distanceM?: number
  ascentM?: number
}

/** Keep metadata requests short enough that an edge request cannot hang. */
export const API_TIMEOUT_MS = 3000

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

export function isRouteId(value: string | null): value is string {
  return value !== null && UUID.test(value)
}

function normalizeOrigin(value: string | undefined, fallback: string): string {
  const candidate = value?.trim() || fallback
  const parsed = new URL(candidate)
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('An HTTP(S) origin is required')
  }
  if (parsed.username || parsed.password || (parsed.pathname !== '/' && parsed.pathname !== '')) {
    throw new Error('An origin must not contain credentials or a path')
  }
  return parsed.origin
}

export function apiOrigin(value: string | undefined): string {
  return normalizeOrigin(value, 'http://localhost:8000')
}

export function siteOrigin(value: string | undefined, requestUrl: string): string {
  return normalizeOrigin(value, new URL(requestUrl).origin)
}

export function routeApiUrl(origin: string, routeId: string): string {
  return `${apiOrigin(origin)}/api/v1/routes/${encodeURIComponent(routeId)}/`
}

/** Run one async operation with a bounded abort deadline. */
export async function withAbortDeadline<T>(
  operation: (signal: AbortSignal) => Promise<T>,
  timeoutMs = API_TIMEOUT_MS,
): Promise<T> {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), timeoutMs)
  try {
    return await operation(controller.signal)
  } finally {
    clearTimeout(timeout)
  }
}

function escapeHtml(value: string): string {
  return value.replace(
    /[&<>"']/g,
    (character) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character] ??
      character,
  )
}

function metadataTag(attribute: 'name' | 'property', name: string, content: string): string {
  return `<meta ${attribute}="${escapeHtml(name)}" content="${escapeHtml(content)}" />`
}

function removeMetadata(html: string): string {
  return html
    .replace(/<title\b[^>]*>[\s\S]*?<\/title>\s*/gi, '')
    .replace(
      /<meta\b[^>]*(?:name|property)=["'](?:description|og:[^"']+|twitter:[^"']+)["'][^>]*>\s*/gi,
      '',
    )
    .replace(/<link\b[^>]*rel=["']canonical["'][^>]*>\s*/gi, '')
}

const czechNumber = (value: number, digits: number) =>
  new Intl.NumberFormat('cs-CZ', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value)

/** What a shared link says under its title: the numbers a rider picks a route by. */
function routeDescription({ distanceM, ascentM }: PublicRoute): string {
  const metrics = [
    distanceM === undefined ? '' : `${czechNumber(distanceM / 1000, 1)} km`,
    ascentM === undefined ? '' : `stoupání ${czechNumber(ascentM, 0)} m`,
  ].filter(Boolean)
  return [...metrics, 'Trasa na kole s mapou, výškovým profilem a GPX ke stažení.'].join(' · ')
}

/** Inject route metadata into the Vite document while preserving the SPA shell. */
export function renderRouteDocument(
  html: string,
  route: PublicRoute,
  publicOrigin: string,
): string {
  const title = `${route.title} · BikeMapy`
  const description = routeDescription(route)
  const canonical = routeUrl(publicOrigin, route.id, route.slug)
  const tags = [
    `<title>${escapeHtml(title)}</title>`,
    metadataTag('name', 'description', description),
    metadataTag('property', 'og:title', title),
    metadataTag('property', 'og:description', description),
    metadataTag('property', 'og:type', 'article'),
    metadataTag('property', 'og:site_name', 'BikeMapy'),
    metadataTag('property', 'og:url', canonical),
    metadataTag('name', 'twitter:card', 'summary'),
    metadataTag('name', 'twitter:title', title),
    metadataTag('name', 'twitter:description', description),
    `<link rel="canonical" href="${escapeHtml(canonical)}" />`,
  ].join('\n    ')
  const cleanHtml = removeMetadata(html)
  // A replacer function, so `$&` in a forum title is not expanded.
  return cleanHtml.replace('</head>', () => `    ${tags}\n  </head>`)
}

/** Parse an API route response without trusting arbitrary fields in the document. */
export function parsePublicRoute(value: unknown, expectedId: string): PublicRoute | null {
  if (!value || typeof value !== 'object') return null
  const route = value as Record<string, unknown>
  if (
    typeof route.id !== 'string' ||
    route.id.toLowerCase() !== expectedId.toLowerCase() ||
    typeof route.slug !== 'string' ||
    !route.slug ||
    typeof route.title !== 'string' ||
    !route.title.trim()
  ) {
    return null
  }
  // The API sends decimals as strings, and null for a metric it does not know.
  const metric = (field: unknown) => {
    const number = typeof field === 'string' && field !== '' ? Number(field) : NaN
    return Number.isFinite(number) ? number : undefined
  }
  const distanceM = metric(route.distance_m)
  const ascentM = metric(route.ascent_m)
  return {
    id: route.id,
    slug: route.slug,
    title: route.title.trim(),
    ...(distanceM === undefined ? {} : { distanceM }),
    ...(ascentM === undefined ? {} : { ascentM }),
  }
}

export async function fetchPublicRoute(
  fetcher: typeof fetch,
  origin: string,
  routeId: string,
  timeoutMs = API_TIMEOUT_MS,
): Promise<PublicRoute | 'gone' | null> {
  return withAbortDeadline(async (signal) => {
    const response = await fetcher(routeApiUrl(origin, routeId), {
      headers: { Accept: 'application/json' },
      signal,
    })
    if (response.status === 404) return 'gone'
    if (!response.ok) return null
    return parsePublicRoute(await response.json(), routeId)
  }, timeoutMs)
}

export function routeIdFromRequest(requestUrl: string): string | null {
  return new URL(requestUrl).searchParams.get('route')
}

export function isRouteRequestPath(pathname: string): boolean {
  return pathname === '/' || pathname === ''
}
