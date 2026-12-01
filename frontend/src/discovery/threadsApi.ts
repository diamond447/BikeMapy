import { apiClient } from '../api/client'

/** One page of routes grouped by forum thread; tests swap this for a list-backed fake. */
export function fetchThreadGroups(query: Record<string, string>, signal: AbortSignal) {
  return apiClient.GET('/api/v1/routes/threads/', {
    params: { query } as never,
    signal,
  })
}
