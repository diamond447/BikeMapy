/** The API gives up on a slow query itself, well before this. */
export const RESPONSE_TIMEOUT_MS = 20_000

/**
 * `fetch` that fails when the server does not start answering in time: a browser alone
 * waits for minutes, and the page would only show that it is loading. Once the answer
 * starts, a slow connection may take as long as it needs.
 */
export async function fetchWithTimeout(
  input: Request | string,
  init: RequestInit = {},
): Promise<Response> {
  const controller = new AbortController()
  const caller = init.signal ?? (input instanceof Request ? input.signal : null)
  const abort = () => controller.abort(caller?.reason)
  if (caller?.aborted) abort()
  caller?.addEventListener('abort', abort, { once: true })
  const timer = setTimeout(
    () => controller.abort(new DOMException('No answer in time', 'TimeoutError')),
    RESPONSE_TIMEOUT_MS,
  )
  try {
    return await fetch(input, { ...init, signal: controller.signal })
  } finally {
    // The caller's abort stays connected, it also stops a body still on its way.
    clearTimeout(timer)
  }
}
