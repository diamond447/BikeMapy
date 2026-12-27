import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { DEFAULT_FILTERS } from '../discovery/state'
import type { Filters } from '../discovery/types'
import { translations } from '../i18n/translations'
import { RouteFilters } from './RouteFilters'

const copy = translations.en

function Harness({
  initial = DEFAULT_FILTERS,
  categoriesEnabled = true,
  onUpdate = vi.fn(),
  onViewport = vi.fn(),
}: {
  initial?: Filters
  categoriesEnabled?: boolean
  onUpdate?: (key: keyof Filters, value: string) => void
  onViewport?: (value: boolean) => void
}) {
  const [filters, setFilters] = useState(initial)
  return (
    <>
      <button type="button" onClick={() => setFilters(DEFAULT_FILTERS)}>
        reset
      </button>
      <RouteFilters
        copy={copy}
        language="en"
        filters={filters}
        categoriesEnabled={categoriesEnabled}
        viewportOnly={false}
        onUpdateFilter={(key, value) => {
          onUpdate(key, value)
          setFilters((current) => ({ ...current, [key]: value }))
        }}
        onViewportOnlyChange={onViewport}
      />
    </>
  )
}

afterEach(cleanup)

describe('RouteFilters', () => {
  it('takes a climb typed with its unit or a space', () => {
    const onUpdate = vi.fn()
    render(<Harness onUpdate={onUpdate} />)
    fireEvent.click(screen.getByRole('button', { name: copy.filterAscent }))
    fireEvent.change(screen.getByLabelText(copy.climbTo), { target: { value: '1 200 m' } })
    expect(onUpdate).toHaveBeenLastCalledWith('max_ascent_m', '1200')
    expect(screen.getByRole('button', { name: /≤ 1,200 m/ })).toBeInTheDocument()
  })

  it('stores kilometres as metres and keeps the typed draft', () => {
    const onUpdate = vi.fn()
    render(<Harness onUpdate={onUpdate} />)
    fireEvent.click(screen.getByRole('button', { name: copy.filterDistance }))
    const from = screen.getByLabelText(copy.distanceFromKm)
    fireEvent.change(from, { target: { value: '12,5' } })
    expect(onUpdate).toHaveBeenLastCalledWith('min_distance_m', '12500')
    expect(from).toHaveValue('12,5')
    fireEvent.change(screen.getByLabelText(copy.distanceToKm), { target: { value: '40' } })
    expect(screen.getByRole('button', { name: /12\.5–40 km/ })).toBeInTheDocument()
    fireEvent.change(from, { target: { value: 'abc' } })
    expect(onUpdate).toHaveBeenCalledTimes(2)
    fireEvent.change(from, { target: { value: '' } })
    expect(onUpdate).toHaveBeenLastCalledWith('min_distance_m', '')
  })

  it('follows outside changes such as clearing filters', () => {
    render(<Harness initial={{ ...DEFAULT_FILTERS, min_distance_m: '3000' }} />)
    fireEvent.click(screen.getByRole('button', { name: /≥ 3 km/ }))
    expect(screen.getByLabelText(copy.distanceFromKm)).toHaveValue('3')
    fireEvent.click(screen.getByRole('button', { name: 'reset' }))
    expect(screen.getByLabelText(copy.distanceFromKm)).toHaveValue('')
  })

  it('edits climb, author, category and year and toggles popovers', () => {
    const onUpdate = vi.fn()
    const onViewport = vi.fn()
    render(<Harness onUpdate={onUpdate} onViewport={onViewport} />)
    const ascent = screen.getByRole('button', { name: copy.filterAscent })
    fireEvent.click(ascent)
    expect(ascent).toHaveAttribute('aria-expanded', 'true')
    fireEvent.change(screen.getByLabelText(copy.climbTo), { target: { value: '800' } })
    expect(screen.getByRole('button', { name: /≤ 800 m/ })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /≤ 800 m/ }))
    expect(screen.getByRole('button', { name: /≤ 800 m/ })).toHaveAttribute(
      'aria-expanded',
      'false',
    )

    fireEvent.click(screen.getByRole('button', { name: copy.author }))
    fireEvent.change(screen.getByLabelText(copy.author), { target: { value: 'Jana' } })
    expect(screen.getByRole('button', { name: `${copy.author}: Jana` })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: copy.category }))
    fireEvent.change(screen.getByLabelText(copy.category), { target: { value: 'gravel' } })
    expect(screen.getByRole('button', { name: `${copy.category}: gravel` })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: copy.filterYear }))
    fireEvent.change(screen.getByLabelText(copy.filterYear), { target: { value: '2012' } })
    expect(onUpdate).toHaveBeenLastCalledWith('year', '2012')
    expect(screen.getByRole('button', { name: `${copy.filterYear} 2012` })).toBeInTheDocument()

    fireEvent.click(screen.getByLabelText(copy.currentViewport))
    expect(onViewport).toHaveBeenCalledWith(true)
  })

  it('hides the category chip when categories are disabled', () => {
    render(<Harness categoriesEnabled={false} />)
    expect(screen.queryByRole('button', { name: copy.category })).not.toBeInTheDocument()
  })
})
