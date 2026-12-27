import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { apiClient } from '../api/client'
import { useSelectedRoute } from './useSelectedRoute'

afterEach(() => vi.restoreAllMocks())

it("does not show the previous route's line while the next one loads", async () => {
  const pending: Record<string, () => void> = {}
  vi.spyOn(apiClient, 'GET').mockImplementation(
    ((path: string, { params }: { params: { path: { route_id: string } } }) =>
      new Promise((resolve) => {
        const id = params.path.route_id
        if (path.includes('geometry')) pending[id] = () => resolve({ data: { id, geometry: null } })
        else resolve({ data: { id } })
      })) as never,
  )
  const copy = { detailsUnavailable: '', geometryUnavailable: '' }
  const { result, rerender } = renderHook(({ id }) => useSelectedRoute(id, 0, copy), {
    initialProps: { id: 'a' },
  })
  await act(async () => pending.a())
  await waitFor(() => expect(result.current.geometry?.id).toBe('a'))

  rerender({ id: 'b' })
  expect(result.current.geometry).toBeNull()
  await act(async () => pending.b())
  await waitFor(() => expect(result.current.geometry?.id).toBe('b'))
})
