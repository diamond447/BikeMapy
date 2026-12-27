import type { Copy, Language } from '../i18n/types'

export function SidebarFooter({
  copy,
  language,
  onToggleLanguage,
}: {
  copy: Copy
  language: Language
  onToggleLanguage: () => void
}) {
  const legalDocumentsUrl = 'https://github.com/diamond447/BikeMapy/blob/main/docs'
  const languageLabel = language === 'en' ? 'EN / CZ' : 'CZ / EN'
  return (
    <footer className="app-footer" aria-label={copy.footer}>
      <div className="app-footer-language">
        <button
          type="button"
          className="language-switcher"
          aria-label={`${languageLabel}: ${copy.changeLanguage}`}
          aria-pressed={language === 'cs'}
          onClick={onToggleLanguage}
        >
          {languageLabel}
        </button>
      </div>
      <span>{copy.independentProject}</span>
      <nav aria-label={copy.footer}>
        <a href={`${legalDocumentsUrl}/terms.md`} target="_blank" rel="noreferrer">
          {copy.terms}
        </a>
        <a href={`${legalDocumentsUrl}/privacy.md`} target="_blank" rel="noreferrer">
          {copy.privacy}
        </a>
        <a href={`${legalDocumentsUrl}/removal-policy.md`} target="_blank" rel="noreferrer">
          {copy.removalPolicy}
        </a>
        {/* AGPL-3.0 section 13: users of the service can get its source. */}
        <a href="https://github.com/diamond447/BikeMapy" target="_blank" rel="noreferrer">
          {copy.sourceCode}
        </a>
      </nav>
      <span className="app-footer-attribution">
        {copy.mapAttribution}:{' '}
        <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">
          OpenStreetMap contributors
        </a>{' '}
        ·{' '}
        <a href="https://cycling.waymarkedtrails.org/" target="_blank" rel="noreferrer">
          Waymarked Trails
        </a>{' '}
        ·{' '}
        <a href="https://www.geonames.org/" target="_blank" rel="noreferrer">
          GeoNames
        </a>
      </span>
    </footer>
  )
}
