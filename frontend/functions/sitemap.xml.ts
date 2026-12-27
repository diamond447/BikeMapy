import { routePagePath } from '../src/routePages'
import { renderSitemap, routeUrl } from '../src/siteMetadata'
import { apiOrigin, siteOrigin, withAbortDeadline } from './metadata'
import type { PagesContext, PagesEnvironment } from './types'

type RoutePage = {
  results?: Array<{ id?: unknown; slug?: unknown }>
  count?: number
}

const PAGE_SIZE = 100
// Keep below the Pages subrequest budget and the sitemap protocol limit.
const MAX_PAGES = 45
// With a cold API cache a page takes half a second; one after another they missed a
// three-second deadline and crawlers got the homepage alone.
const PARALLEL_PAGES = 5
const DEADLINE_MS = 20_000

async function fetchRouteUrls(fetcher: typeof fetch, api: string, site: string): Promise<string[]> {
  return withAbortDeadline(async (signal) => {
    const fetchPage = async (page: number): Promise<RoutePage> => {
      const endpoint = new URL('/api/v1/routes/', `${api}/`)
      endpoint.searchParams.set('page', String(page))
      endpoint.searchParams.set('page_size', String(PAGE_SIZE))
      const response = await fetcher(endpoint, {
        headers: { Accept: 'application/json' },
        signal,
      })
      if (!response.ok) throw new Error(`Route catalogue returned ${response.status}`)
      return (await response.json()) as RoutePage
    }
    const first = await fetchPage(1)
    const pageCount = Math.ceil(Number(first.count) / PAGE_SIZE)
    // Better the static fallback than an incomplete sitemap.
    if (!(pageCount <= MAX_PAGES)) throw new Error('Route catalogue exceeds the sitemap capacity')
    const pages = [first]
    for (let page = 2; page <= pageCount; page += PARALLEL_PAGES) {
      const batch = Array.from(
        { length: Math.min(PARALLEL_PAGES, pageCount - page + 1) },
        (_, index) => fetchPage(page + index),
      )
      pages.push(...(await Promise.all(batch)))
    }
    return pages
      .flatMap((page) => page.results ?? [])
      .flatMap((route) =>
        route && typeof route.id === 'string' && typeof route.slug === 'string' && route.slug
          ? [routeUrl(site, route.id, route.slug)]
          : [],
      )
  }, DEADLINE_MS)
}

/** pages.json of the static catalogue: the id and the name of every route. */
async function cataloguePages(env: PagesEnvironment, site: string): Promise<string[]> {
  const pages = await env.CATALOGUE?.get('pages.json')
  if (!pages) throw new Error('The catalogue has no list of pages')
  return ((await pages.json()) as [string, string][]).map(
    ([id, name]) => site + routePagePath(id, name),
  )
}

export async function onRequest({ request, env, next }: PagesContext): Promise<Response> {
  if (request.method !== 'GET') return next()
  try {
    const site = siteOrigin(env.PUBLIC_SITE_URL ?? env.VITE_PUBLIC_SITE_URL, request.url)
    const urls = env.VITE_STATIC_CATALOGUE_URL
      ? await cataloguePages(env, site)
      : await fetchRouteUrls(fetch, apiOrigin(env.PUBLIC_API_ORIGIN ?? env.VITE_API_URL), site)
    return new Response(renderSitemap(site, urls), {
      headers: {
        'cache-control': 'public, max-age=300, s-maxage=300',
        'content-type': 'application/xml; charset=UTF-8',
      },
    })
  } catch {
    // Keep the generated homepage-only sitemap available during API outages.
    return next()
  }
}
