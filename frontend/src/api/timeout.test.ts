import { afterEach, beforeEach, expect, test, vi } from 'vitest'

import { fetchWithTimeout, RESPONSE_TIMEOUT_MS } from './timeout'

/** A server that takes the request and never answers. */
const hanging = vi.fn(
  (_request: Request, { signal }: { signal: AbortSignal }) =>
    new Promise<Response>((_resolve, reject) => {
      const stop = () => reject(signal.reason as Error)
      if (signal.aborted) stop()
      signal.addEventListener('abort', stop)
    }),
)

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', hanging)
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

test('gives up on a server that does not answer', async () => {
  const answer = expect(
    fetchWithTimeout(new Request('https://api.example/routes/')),
  ).rejects.toMatchObject({ name: 'TimeoutError' })
  await vi.advanceTimersByTimeAsync(RESPONSE_TIMEOUT_MS)
  await answer
})

test('passes on the abort of the caller', async () => {
  const controller = new AbortController()
  const request = new Request('https://api.example/routes/', { signal: controller.signal })
  const answer = expect(fetchWithTimeout(request)).rejects.toMatchObject({ name: 'AbortError' })
  controller.abort()
  await answer
  await expect(fetchWithTimeout(request)).rejects.toMatchObject({ name: 'AbortError' })
})

test('leaves an answer that already started alone', async () => {
  let signal: AbortSignal | undefined
  vi.stubGlobal(
    'fetch',
    vi.fn((_request: Request, init: { signal: AbortSignal }) => {
      signal = init.signal
      return Promise.resolve(new Response('{}'))
    }),
  )
  await fetchWithTimeout(new Request('https://api.example/routes/'))
  await vi.advanceTimersByTimeAsync(RESPONSE_TIMEOUT_MS * 2)
  expect(signal?.aborted).toBe(false)
})
