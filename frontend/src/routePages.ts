/**
 * The HTML page of a route, which a Pages Function (functions/catalogue.ts) makes from the
 * route's file in the static catalogue, so search engines and link previews see each route
 * without a script. The page is the app's own shell with the route's words in it; the app
 * takes over once it loads.
 */
import type { components } from './api/generated/schema'
import { fold } from './api/staticCatalogue'
import { normalizePublicSiteUrl } from './siteMetadata'

type Route = components['schemas']['RouteSummary']

const PAGE = /^\/trasa\/[^/]+\/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\/?$/i

/** The route a page's path names, or null on any other path. */
export function routeIdFromPath(pathname: string): string | null {
  return PAGE.exec(pathname)?.[1].toLowerCase() ?? null
}

export function routePagePath(id: string, name: string): string {
  const words = fold(name).match(/[a-z0-9]+/g) ?? []
  return `/trasa/${words.join('-').slice(0, 70).replace(/-$/, '') || 'trasa'}/${id}`
}

/**
 * The forum thread's title names a route; the stored title adds the author and date.
 * `_page_name` in backend/apps/catalogue/static_catalogue.py does the same for the sitemap.
 */
const nameOf = (route: Route): string => route.sources[0]?.posts[0]?.thread_title ?? route.title

/** The app's address of a route. */
export function routePageUrl(site: string, route: Route): string {
  return new URL(routePagePath(route.id, nameOf(route)), normalizePublicSiteUrl(site)).href
}

const ENTITIES: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
}
const escape = (text: string) => text.replace(/[&<>"']/g, (character) => ENTITIES[character])

const kilometres = (metres: string) =>
  `${(Number(metres) / 1000).toLocaleString('cs-CZ', { maximumFractionDigits: 1, minimumFractionDigits: 1 })} km`

function facts(route: Route): string[] {
  const post = route.sources[0]?.posts[0]
  return [
    route.distance_m ? kilometres(route.distance_m) : '',
    route.ascent_m && Number(route.ascent_m) > 0
      ? `stoupání ${Math.round(Number(route.ascent_m))} m`
      : '',
    post?.author ? `autor ${post.author}` : '',
    post?.posted_at
      ? new Date(post.posted_at).toLocaleDateString('cs-CZ', { timeZone: 'Europe/Prague' })
      : '',
  ].filter(Boolean)
}

/** The forum's threads moved to MTBiker; a post is on whichever its address says. */
export function forumName(url: string | undefined): string {
  return /^https?:\/\/(www\.)?mtbiker\./.test(url ?? '') ? 'MTBiker' : 'Bike-Forum'
}

export function renderRoutePage(shell: string, route: Route, site: string): string {
  const name = nameOf(route)
  const url = routePageUrl(site, route)
  const title = escape(
    `${[name, route.distance_m ? kilometres(route.distance_m) : ''].filter(Boolean).join(', ')} · BikeMapy`,
  )
  const post = route.sources[0]?.posts[0]
  const forum = forumName(post?.url)
  const about = escape(`Cyklotrasa z fóra ${forum}: ${facts(route).join(', ')}. Mapa a GPX.`)
  const tags = [
    `<title>${title}</title>`,
    `<meta name="description" content="${about}" />`,
    `<meta property="og:title" content="${title}" />`,
    `<meta property="og:description" content="${about}" />`,
    `<meta property="og:type" content="article" />`,
    `<meta property="og:site_name" content="BikeMapy" />`,
    `<meta property="og:locale" content="cs_CZ" />`,
    `<meta property="og:url" content="${url}" />`,
    `<meta name="twitter:card" content="summary" />`,
    `<link rel="canonical" href="${url}" />`,
  ].join('\n    ')
  const body = [
    `<main><h1>${escape(name)}</h1><p>${escape(facts(route).join(' · '))}</p>`,
    post ? `<p><a href="${escape(post.url)}">Příspěvek na ${forum}</a></p>` : '',
    '<p><a href="/">Všechny trasy na mapě</a></p></main>',
  ].join('')
  // Replacer functions, so `$&` in a forum title is not expanded.
  return shell
    .replace(/<html lang="[^"]*"/, () => '<html lang="cs"')
    .replace(/<title\b[^>]*>[\s\S]*?<\/title>\s*/gi, '')
    .replace(
      /<meta\b[^>]*(?:name|property)="(?:description|og:[^"]+|twitter:[^"]+)"[^>]*>\s*/gi,
      '',
    )
    .replace(/<link\b[^>]*rel="canonical"[^>]*>\s*/gi, '')
    .replace('</head>', () => `    ${tags}\n  </head>`)
    .replace('<div id="root"></div>', () => `<div id="root">${body}</div>`)
}
