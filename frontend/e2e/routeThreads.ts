type ListBody = {
  count: number
  next: string | null
  previous: null
  results: Array<{ id: string }>
}

/**
 * The route list as the list endpoint serves it, or, for /routes/threads/, as thread groups:
 * one group per route, the route inside, so the list shows the same cards.
 */
export function listOrThreads(pathname: string, body: ListBody) {
  if (!pathname.endsWith('/threads/')) return body
  return {
    count: body.results.length,
    next: null,
    previous: null,
    route_count: body.count,
    results: body.results.map((route, index) => ({
      thread: { id: index + 1, title: `Thread ${index + 1}`, url: `https://f.test/${index + 1}` },
      route_count: 1,
      min_distance_m: null,
      max_distance_m: null,
      bounds: null,
      route,
    })),
  }
}
