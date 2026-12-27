import { useState } from 'react'

import type { Filters } from '../discovery/types'
import type { Copy, Language } from '../i18n/types'

type FilterKey = 'distance' | 'ascent' | 'author' | 'year' | 'category'

const FIRST_YEAR = 2005

function numberFormat(language: Language, fractionDigits = 0) {
  return new Intl.NumberFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', {
    maximumFractionDigits: fractionDigits,
  })
}

/** A kilometre field over a filter stored in metres; keeps the typed text while editing. */
function KilometreInput({
  label,
  metres,
  onChange,
}: {
  label: string
  metres: string
  onChange: (metres: string) => void
}) {
  const fromMetres = (value: string) => (value === '' ? '' : String(Number(value) / 1000))
  const [draft, setDraft] = useState(() => fromMetres(metres))
  const [seenMetres, setSeenMetres] = useState(metres)
  if (metres !== seenMetres) {
    // Follow outside changes (clearing filters, URL state) but not our own round trips.
    setSeenMetres(metres)
    const parsed = Number(draft.replace(',', '.'))
    const ownValue = draft.trim() === '' ? '' : String(Math.round(parsed * 1000))
    if (ownValue !== metres) setDraft(fromMetres(metres))
  }
  return (
    <label className="filter-field">
      <span>{label}</span>
      <input
        aria-label={label}
        inputMode="decimal"
        value={draft}
        onChange={(event) => {
          const value = event.target.value
          setDraft(value)
          const parsed = Number(value.replace(',', '.'))
          if (value.trim() === '') onChange('')
          else if (Number.isFinite(parsed) && parsed >= 0)
            onChange(String(Math.round(parsed * 1000)))
        }}
      />
    </label>
  )
}

function rangeLabel(
  name: string,
  low: string,
  high: string,
  unit: string,
  format: (value: string) => string,
) {
  if (low && high) return `${name} ${format(low)}–${format(high)} ${unit}`
  if (low) return `${name} ≥ ${format(low)} ${unit}`
  if (high) return `${name} ≤ ${format(high)} ${unit}`
  return name
}

function Chevron() {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="m6 9 6 6 6-6"
        stroke="currentColor"
        strokeWidth="2.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  )
}

export function RouteFilters({
  copy,
  language,
  filters,
  categoriesEnabled,
  viewportOnly,
  onUpdateFilter,
  onViewportOnlyChange,
}: {
  copy: Copy
  language: Language
  filters: Filters
  categoriesEnabled: boolean
  viewportOnly: boolean
  onUpdateFilter: (key: keyof Filters, value: string) => void
  onViewportOnlyChange: (value: boolean) => void
}) {
  const [open, setOpen] = useState<FilterKey | null>(null)
  const kilometres = (metres: string) => numberFormat(language, 1).format(Number(metres) / 1000)
  const metres = (value: string) => numberFormat(language).format(Number(value))
  const years = Array.from(
    { length: new Date().getFullYear() - FIRST_YEAR + 1 },
    (_, index) => new Date().getFullYear() - index,
  )
  const chips: { key: FilterKey; label: string; active: boolean }[] = [
    {
      key: 'distance',
      label: rangeLabel(
        copy.filterDistance,
        filters.min_distance_m,
        filters.max_distance_m,
        'km',
        kilometres,
      ),
      active: Boolean(filters.min_distance_m || filters.max_distance_m),
    },
    {
      key: 'ascent',
      label: rangeLabel(copy.filterAscent, filters.min_ascent_m, filters.max_ascent_m, 'm', metres),
      active: Boolean(filters.min_ascent_m || filters.max_ascent_m),
    },
    {
      key: 'author',
      label: filters.author ? `${copy.author}: ${filters.author}` : copy.author,
      active: Boolean(filters.author),
    },
    ...(categoriesEnabled
      ? [
          {
            key: 'category' as const,
            label: filters.category ? `${copy.category}: ${filters.category}` : copy.category,
            active: Boolean(filters.category),
          },
        ]
      : []),
  ]
  const chip = ({ key, label, active }: (typeof chips)[number]) => (
    <button
      key={key}
      type="button"
      className={`filter-chip ${active ? 'is-active' : ''}`}
      aria-expanded={open === key}
      aria-controls={`filter-${key}`}
      onClick={() => setOpen((current) => (current === key ? null : key))}
    >
      {label}
      <Chevron />
    </button>
  )
  return (
    <div className="route-filters">
      <div className="filter-chips">
        {chips.map(chip)}
        <span className="filter-break" aria-hidden="true" />
        {chip({
          key: 'year',
          label: filters.year ? `${copy.filterYear} ${filters.year}` : copy.filterYear,
          active: Boolean(filters.year),
        })}
        <label className={`filter-chip filter-toggle ${viewportOnly ? 'is-active' : ''}`}>
          <input
            type="checkbox"
            className="sr-only"
            checked={viewportOnly}
            onChange={(event) => onViewportOnlyChange(event.target.checked)}
          />
          <span>{copy.currentViewport}</span>
        </label>
      </div>
      <div id="filter-distance" className="filter-popover" hidden={open !== 'distance'}>
        <KilometreInput
          label={copy.distanceFromKm}
          metres={filters.min_distance_m}
          onChange={(value) => onUpdateFilter('min_distance_m', value)}
        />
        <KilometreInput
          label={copy.distanceToKm}
          metres={filters.max_distance_m}
          onChange={(value) => onUpdateFilter('max_distance_m', value)}
        />
      </div>
      <div id="filter-ascent" className="filter-popover" hidden={open !== 'ascent'}>
        {(
          [
            ['min_ascent_m', copy.climbFrom],
            ['max_ascent_m', copy.climbTo],
          ] as const
        ).map(([key, label]) => (
          <label key={key} className="filter-field">
            <span>{label}</span>
            <input
              aria-label={label}
              inputMode="numeric"
              value={filters[key]}
              // "600 m" would be an error to the API.
              onChange={(event) => onUpdateFilter(key, event.target.value.replace(/\D/g, ''))}
            />
          </label>
        ))}
      </div>
      <div id="filter-author" className="filter-popover" hidden={open !== 'author'}>
        <label className="filter-field is-wide">
          <span>{copy.author}</span>
          <input
            aria-label={copy.author}
            value={filters.author}
            onChange={(event) => onUpdateFilter('author', event.target.value)}
            placeholder={copy.authorPlaceholder}
          />
        </label>
      </div>
      {categoriesEnabled && (
        <div id="filter-category" className="filter-popover" hidden={open !== 'category'}>
          <label className="filter-field is-wide">
            <span>{copy.category}</span>
            <input
              aria-label={copy.category}
              value={filters.category}
              onChange={(event) => onUpdateFilter('category', event.target.value)}
              placeholder={copy.categoryPlaceholder}
            />
          </label>
        </div>
      )}
      <div id="filter-year" className="filter-popover" hidden={open !== 'year'}>
        <label className="filter-field is-wide">
          <span>{copy.filterYear}</span>
          <select
            aria-label={copy.filterYear}
            value={filters.year}
            onChange={(event) => onUpdateFilter('year', event.target.value)}
          >
            <option value="">{copy.anyYear}</option>
            {years.map((year) => (
              <option key={year} value={String(year)}>
                {year}
              </option>
            ))}
          </select>
        </label>
      </div>
    </div>
  )
}
