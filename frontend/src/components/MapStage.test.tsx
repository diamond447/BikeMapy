import { createRef } from 'react'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { translations } from '../i18n/translations'
import { MapStage } from './MapStage'

const props = {
  mapNode: createRef<HTMLDivElement>(),
  copy: translations.cs,
  filters: { search: '', author: '', year: '', category: '', minDistance: '', maxDistance: '' },
  hoveredRouteId: null,
  loading: false,
  error: null,
  mapError: null,
  mapMode: undefined,
  routeCount: 0,
  showRouteCount: true,
  onRetryMap: vi.fn(),
  onRetryData: vi.fn(),
} as unknown as Parameters<typeof MapStage>[0]

describe('MapStage', () => {
  it('asks to zoom in instead of offering a retry when zoomed out too far', () => {
    render(<MapStage {...props} zoomedOut />)
    expect(screen.getAllByText(/příliš oddálená/i).length).toBeGreaterThan(0)
    expect(screen.queryByRole('button', { name: /zkusit znovu/i })).not.toBeInTheDocument()
  })

  it('keeps the retry for a real failure', () => {
    render(<MapStage {...props} error="Data mapy se nepodařilo načíst" />)
    expect(screen.getByRole('button', { name: /zkusit znovu/i })).toBeInTheDocument()
  })
})
