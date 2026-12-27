/** Minimal Cloudflare Pages Function types kept local to avoid shipping a runtime dependency. */
export type PagesEnvironment = {
  /** Public read-only API origin. VITE_API_URL is also accepted for existing deployments. */
  PUBLIC_API_ORIGIN?: string
  VITE_API_URL?: string
  /** Canonical site origin. The request origin is used for previews when omitted. */
  PUBLIC_SITE_URL?: string
  VITE_PUBLIC_SITE_URL?: string
  /** Set for a site without the API, which nothing here may then ask. */
  VITE_STATIC_CATALOGUE_URL?: string
  /** The R2 bucket behind that URL. */
  CATALOGUE?: CatalogueBucket
  /** Private R2 bucket for route reports, only for a site without the API. */
  REPORTS?: ReportBucket
  TURNSTILE_SECRET_KEY?: string
}

type CatalogueBucket = {
  list: (options: { prefix: string }) => Promise<{ objects: { key: string; uploaded: Date }[] }>
  get: (key: string) => Promise<{ json: () => Promise<unknown> } | null>
}

type ReportBucket = {
  list: (options: { limit: number }) => Promise<{ objects: unknown[] }>
  /** Null when the condition does not hold. */
  put: (key: string, value: string, options: { onlyIf: Headers }) => Promise<object | null>
}

export type PagesContext = {
  request: Request
  env: PagesEnvironment
  /** The [name] parts of the file's path. */
  params?: Record<string, string | string[]>
  next: (input?: Request | string, init?: ResponseInit) => Promise<Response>
}
