import createClient from 'openapi-fetch'

import type { paths } from './generated/schema'
import { createStaticFetch } from './staticCatalogue'
import { fetchWithTimeout } from './timeout'

export const apiBaseUrl = import.meta.env.VITE_API_URL ?? 'http://localhost:8000'

/**
 * Where the exported catalogue lives (`export_static_catalogue`), with a trailing slash;
 * unset, the API answers as before.
 */
const configuredCatalogue = import.meta.env.VITE_STATIC_CATALOGUE_URL?.trim()
export const staticCatalogueUrl = configuredCatalogue
  ? new URL(configuredCatalogue, window.location.origin).href
  : null

// Generated paths already start with `/api/v1`.
export const apiClient = createClient<paths>({
  baseUrl: apiBaseUrl,
  fetch: staticCatalogueUrl ? createStaticFetch(staticCatalogueUrl) : fetchWithTimeout,
})
