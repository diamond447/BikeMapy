/* eslint-disable react-refresh/only-export-components -- detail helpers share the feature contract. */
import { useEffect, useState } from 'react'

import type { Route } from '../discovery/types'
import { trackProductEvent } from '../analytics'
import type { Copy, Language } from '../i18n/types'

export type ElevationPoint = { distance_m: number; elevation_m: number }

/** Kilometres in the reader's number format: 88,5 km in Czech, 88.5 km in English. */
export function formatKilometres(value: string | number | null | undefined, language: Language) {
  if (value === null || value === undefined || value === '') return '—'
  const metres = Number(value)
  if (!Number.isFinite(metres)) return '—'
  const format = new Intl.NumberFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  })
  return `${format.format(metres / 1000)} km`
}

/**
 * A route's name and its byline. Generated titles read "Thread — author · date"; the
 * list and detail show the thread as the name and the first forum post as the byline.
 */
export function routeHeading(route: Route, language: Language): { name: string; byline: string } {
  const post = route.sources[0]?.posts[0]
  const thread = post?.thread_title
  const [name, rest = ''] =
    thread && route.title.startsWith(`${thread} — `)
      ? [thread, route.title.slice(thread.length + 3)]
      : route.title.split(' — ')
  if (!post?.author) return { name, byline: rest }
  const date = post.posted_at
    ? new Intl.DateTimeFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', {
        dateStyle: 'medium',
      }).format(new Date(post.posted_at))
    : ''
  return { name, byline: date ? `${post.author} · ${date}` : post.author }
}

export function hasMetric(value: string | null | undefined): value is string {
  return value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value))
}

export function formatMetres(value: string | number | null | undefined, language: Language) {
  const format = new Intl.NumberFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', {
    maximumFractionDigits: 0,
  })
  return `${format.format(Number(value))} m`
}

/** Mapy.com exports some routes without heights: they come with no climb and no descent. */
export function hasElevation({ ascent_m, descent_m }: Pick<Route, 'ascent_m' | 'descent_m'>) {
  return hasMetric(ascent_m) && (Number(ascent_m) > 0 || Number(descent_m) > 0)
}

export function routeStatus(status: string, copy: Copy): string {
  if (status === 'verified') return copy.verifiedSource
  if (status === 'available' || status === 'community') return copy.communitySource
  if (status === 'unavailable') return copy.unavailableSource
  return copy.unknownSource
}

const PROFILE_WIDTH = 328
const PROFILE_HEIGHT = 96

export function ElevationProfile({
  points,
  copy,
  language,
  onHover,
}: {
  points: ElevationPoint[]
  copy: Copy
  language: Language
  onHover?: (fraction: number | null) => void
}) {
  const [active, setActive] = useState<number | null>(null)
  useEffect(() => () => onHover?.(null), [onHover])
  if (!points.length) return null
  // A route without elevation data comes back as a flat line at 0 m; there is nothing to show.
  if (points.every((point) => point.elevation_m === 0)) return null
  const minimum = Math.min(...points.map((point) => point.elevation_m))
  const maximum = Math.max(...points.map((point) => point.elevation_m))
  const distance = Math.max(points.at(-1)?.distance_m ?? 0, 1)
  const range = Math.max(maximum - minimum, 1)
  const x = (point: ElevationPoint) => (point.distance_m / distance) * PROFILE_WIDTH
  const y = (point: ElevationPoint) =>
    PROFILE_HEIGHT - 4 - ((point.elevation_m - minimum) / range) * (PROFILE_HEIGHT - 12)
  const line = points
    .map((point, index) => `${index ? 'L' : 'M'}${x(point).toFixed(1)} ${y(point).toFixed(1)}`)
    .join(' ')
  const area = `${line} L${PROFILE_WIDTH} ${PROFILE_HEIGHT} L0 ${PROFILE_HEIGHT} Z`
  const kilometres = (metres: number) =>
    new Intl.NumberFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', {
      maximumFractionDigits: 1,
    }).format(metres / 1000)
  const current = active === null ? null : points[active]
  const track = (clientX: number, target: SVGSVGElement) => {
    const box = target.getBoundingClientRect()
    const fraction = Math.min(1, Math.max(0, (clientX - box.left) / Math.max(box.width, 1)))
    const wanted = fraction * distance
    let index = 0
    while (index < points.length - 1 && points[index + 1].distance_m <= wanted) index += 1
    setActive(index)
    onHover?.(points[index].distance_m / distance)
  }
  return (
    <figure className="elevation-profile" aria-labelledby="elevation-profile-title">
      <figcaption>
        <span id="elevation-profile-title">{copy.elevationProfile}</span>
        <span className="elevation-readout" aria-live="polite">
          {current
            ? copy.elevationAt(kilometres(current.distance_m), Math.round(current.elevation_m))
            : copy.elevationRange(Math.round(minimum), Math.round(maximum))}
        </span>
      </figcaption>
      <svg
        viewBox={`0 0 ${PROFILE_WIDTH} ${PROFILE_HEIGHT}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={`${copy.elevationProfile}: ${copy.elevationRange(
          Math.round(minimum),
          Math.round(maximum),
        )}, ${kilometres(distance)} km`}
        onPointerMove={(event) => track(event.clientX, event.currentTarget)}
        onPointerDown={(event) => track(event.clientX, event.currentTarget)}
        onPointerLeave={() => {
          setActive(null)
          onHover?.(null)
        }}
      >
        <path className="elevation-area" d={area} />
        <path className="elevation-line" d={line} />
        {current && (
          <>
            <line
              className="elevation-cursor"
              x1={x(current)}
              x2={x(current)}
              y1={0}
              y2={PROFILE_HEIGHT}
            />
            <circle className="elevation-dot" cx={x(current)} cy={y(current)} r={4.5} />
          </>
        )}
      </svg>
      <div className="elevation-axis" aria-hidden="true">
        <span>0 km</span>
        <span>{kilometres(distance / 2)} km</span>
        <span>{kilometres(distance)} km</span>
      </div>
    </figure>
  )
}

/** Some of the forum's threads moved to MTBiker; a post's address says where it is. */
export function forumNames(route: Pick<Route, 'sources'>): string {
  const names = route.sources.flatMap(({ posts }) =>
    posts.map(({ url }) => (/^https?:\/\/(www\.)?mtbiker\./.test(url) ? 'MTBiker' : 'Bike-Forum')),
  )
  return [...new Set(names)].join(', ') || 'Bike-Forum'
}

export function RouteSources({
  route,
  copy,
  language,
}: {
  route: Route
  copy: Copy
  language: Language
}) {
  const dateFormatter = new Intl.DateTimeFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', {
    dateStyle: 'medium',
  })
  const several = route.sources.length > 1
  return (
    <section className="source-section" aria-labelledby="route-sources-title">
      <h3 id="route-sources-title">{copy.forumSource(forumNames(route))}</h3>
      {route.sources.length ? (
        <ul className="source-list">
          {route.sources.map((source) => (
            <li key={source.mapy_url}>
              {source.posts.map((post) => (
                <a
                  key={post.url}
                  className="source-post"
                  href={post.url}
                  target="_blank"
                  rel="noreferrer"
                  aria-label={copy.sourceLink(post.thread_title)}
                  onClick={() => trackProductEvent('original_source_click', route.id)}
                >
                  <span className="source-thread">{post.thread_title || post.url}</span>
                  {post.author && (
                    <span className="source-meta">
                      {copy.postBy(
                        post.author,
                        post.posted_at ? dateFormatter.format(new Date(post.posted_at)) : '',
                      )}
                    </span>
                  )}
                </a>
              ))}
              {several && (
                <a
                  className="source-mapy"
                  href={source.mapy_url}
                  target="_blank"
                  rel="noreferrer"
                  aria-label={copy.mapyLink}
                  onClick={() => trackProductEvent('original_source_click', route.id)}
                >
                  {source.title || copy.mapyLink}
                </a>
              )}
              {source.last_successful_check_at ? (
                <time className="source-checked" dateTime={source.last_successful_check_at}>
                  {copy.sourceVerified(
                    dateFormatter.format(new Date(source.last_successful_check_at)),
                  )}
                </time>
              ) : source.last_checked_at ? (
                <time className="source-checked" dateTime={source.last_checked_at}>
                  {copy.sourceChecked(dateFormatter.format(new Date(source.last_checked_at)))}
                </time>
              ) : null}
              {source.status === 'unavailable' && (
                <span className="source-checked">{routeStatus(source.status, copy)}</span>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="no-sources">{copy.noSources}</p>
      )}
    </section>
  )
}
