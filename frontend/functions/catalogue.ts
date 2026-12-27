import { renderRoutePage } from '../src/routePages'
import { isRouteId, siteOrigin } from './metadata'
import type { PagesContext } from './types'

type RouteFile = { route: Parameters<typeof renderRoutePage>[1] }

/**
 * The page of a route from its file in the static catalogue's bucket. It reads the bucket
 * itself, not the public address, so a route that is no longer published has no page from
 * that moment on, in old deployments of the site as well.
 */
export async function routePage(context: PagesContext, id: unknown): Promise<Response> {
  const { request, env, next } = context
  const shell = await next(new URL('/', request.url).href)
  if (!env.CATALOGUE || typeof id !== 'string' || !isRouteId(id) || !shell.ok) return shell
  let page: string | null = null
  try {
    // r/<id>.<hash>.json; while a changed route is being published there are two.
    const { objects } = await env.CATALOGUE.list({ prefix: `r/${id.toLowerCase()}.` })
    const [file] = objects.sort((a, b) => b.uploaded.getTime() - a.uploaded.getTime())
    const stored = file && (await env.CATALOGUE.get(file.key))
    if (stored) {
      const { route } = (await stored.json()) as RouteFile
      const site = siteOrigin(env.PUBLIC_SITE_URL ?? env.VITE_PUBLIC_SITE_URL, request.url)
      page = renderRoutePage(await shell.clone().text(), route, site)
    }
  } catch {
    // The app can still open the route, or say what is wrong.
    return shell
  }
  const headers = new Headers(shell.headers)
  for (const name of ['etag', 'content-length']) headers.delete(name)
  headers.set('content-type', 'text/html; charset=UTF-8')
  headers.set('cache-control', 'public, max-age=60')
  // The app itself tells the visitor that the route does not exist.
  return new Response(page ?? shell.body, { status: page === null ? 404 : 200, headers })
}
