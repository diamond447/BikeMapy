import { routePage } from './catalogue'
import {
  apiOrigin,
  fetchPublicRoute,
  isRouteId,
  isRouteRequestPath,
  renderRouteDocument,
  routeIdFromRequest,
  siteOrigin,
} from './metadata'
import type { PagesContext } from './types'

/** Add link-preview metadata to a shared route URL; other requests pass through. */
export async function onRequest(context: PagesContext): Promise<Response> {
  const { request, env, next } = context
  if (request.method !== 'GET' || !isRouteRequestPath(new URL(request.url).pathname)) {
    return next()
  }
  const routeId = routeIdFromRequest(request.url)
  if (!isRouteId(routeId)) return next()
  if (env.VITE_STATIC_CATALOGUE_URL) return routePage(context, routeId)

  let response: Response | null = null
  try {
    // Fetch the route while Pages serves the shell.
    const routePromise = fetchPublicRoute(
      fetch,
      apiOrigin(env.PUBLIC_API_ORIGIN ?? env.VITE_API_URL),
      routeId,
    ).catch(() => null)
    response = await next()
    if (!response.ok) return response
    const route = await routePromise
    if (!route) return response
    if (route === 'gone') {
      // The page still opens and says so; search engines drop the removed route.
      return new Response(response.body, { status: 404, headers: response.headers })
    }
    const html = await response.text()
    const origin = siteOrigin(env.PUBLIC_SITE_URL ?? env.VITE_PUBLIC_SITE_URL, request.url)
    const body = renderRouteDocument(html, route, origin)
    const headers = new Headers(response.headers)
    headers.set('content-type', 'text/html; charset=UTF-8')
    headers.set('cache-control', 'public, max-age=60, s-maxage=60')
    return new Response(body, { status: response.status, headers })
  } catch {
    // Still serve the shell; it can be returned only while its body is unread.
    return response && !response.bodyUsed ? response : next()
  }
}
