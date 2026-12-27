import { isRouteId } from '../../../../metadata'
import type { PagesContext } from '../../../../types'

/**
 * Takes a route report when the site has no API. The path, the request and the answers
 * are those of the API (backend/apps/reports), so the form does not know the difference.
 * A report waits in a private bucket until `import_reports` collects it into the
 * administration; nothing here can read or change the catalogue.
 */

const REASONS = [
  'incorrect_route',
  'source_attribution',
  'author_removal',
  'rights_holder',
  'other',
]
const VERIFY_URL = 'https://challenges.cloudflare.com/turnstile/v0/siteverify'
const VERIFY_TIMEOUT_MS = 5_000
const MAX_BODY_BYTES = 32_768
// Collected every day; more than this waiting means abuse or a broken import.
const MAX_WAITING = 200

function answer(status: number, payload: Record<string, unknown>): Response {
  return Response.json(payload, { status, headers: { 'cache-control': 'no-store' } })
}

// `import_reports` refuses what is not text (NUL, half a surrogate pair) and would keep
// the report for good; the visitor must learn of every other mistake here.
const text = (value: unknown): string =>
  typeof value === 'string' ? value.replace(/(?![\t\n\r])[\p{Cc}\p{Cs}]/gu, '').trim() : ''
const EMAIL =
  /^[\w!#$%&'*+/=?^`{|}~-]+(\.[\w!#$%&'*+/=?^`{|}~-]+)*@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/i

async function verified(token: string, secret: string, address: string | null): Promise<boolean> {
  const body = new FormData()
  body.set('secret', secret)
  body.set('response', token)
  if (address) body.set('remoteip', address)
  try {
    const response = await fetch(VERIFY_URL, {
      method: 'POST',
      body,
      signal: AbortSignal.timeout(VERIFY_TIMEOUT_MS),
    })
    const result = (await response.json()) as { success?: unknown }
    return response.ok && result.success === true
  } catch {
    return false
  }
}

/** The same text for the same route is one report: its name in the bucket. */
async function fingerprint(route: string, reason: string, message: string): Promise<string> {
  const canonical = [route, reason, message.split(/\s+/).join(' ').toLowerCase()].join('|')
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(canonical))
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('')
}

export async function onRequestPost({ request, env, params }: PagesContext): Promise<Response> {
  if (!env.REPORTS || !env.TURNSTILE_SECRET_KEY) {
    return answer(503, { detail: 'Reports are not available.' })
  }
  const route = String(params?.id).toLowerCase()
  if (!isRouteId(route)) return answer(404, { detail: 'Not found.' })

  const raw = await request.arrayBuffer()
  if (raw.byteLength > MAX_BODY_BYTES) return answer(413, { detail: 'The report is too long.' })
  let values: Record<string, unknown>
  try {
    values = Object(JSON.parse(new TextDecoder().decode(raw))) as Record<string, unknown>
  } catch {
    return answer(400, { detail: 'The request is not valid JSON.' })
  }

  const reason = text(values.reason)
  const message = text(values.message)
  const email = text(values.contact_email)
  const errors: Record<string, string[]> = {}
  if (!REASONS.includes(reason)) errors.reason = ['Choose one of the reasons.']
  // Characters as Python counts them, not UTF-16 units.
  const length = [...message].length
  if (length < 10 || length > 5000) {
    errors.message = ['Write between 10 and 5000 characters.']
  }
  if (email && (email.length > 254 || !EMAIL.test(email))) {
    errors.contact_email = ['Enter a valid email address.']
  }
  if (Object.keys(errors).length > 0) return answer(400, errors)

  if (text(values.website)) return answer(400, { detail: 'Unable to submit this report.' })
  const address = request.headers.get('cf-connecting-ip')
  if (!(await verified(text(values.turnstile_token), env.TURNSTILE_SECRET_KEY, address))) {
    return answer(400, { detail: 'Security verification failed.' })
  }

  const waiting = await env.REPORTS.list({ limit: MAX_WAITING })
  if (waiting.objects.length >= MAX_WAITING) {
    return answer(429, { detail: 'Report rate limit reached.' })
  }
  const stored = await env.REPORTS.put(
    `${await fingerprint(route, reason, message)}.json`,
    JSON.stringify({
      route,
      reason,
      message,
      contact_email: email,
      submitted_at: new Date().toISOString(),
    }),
    { onlyIf: new Headers({ 'if-none-match': '*' }) },
  )
  if (!stored) return answer(409, { detail: 'A matching report was already submitted.' })
  return answer(201, { status: 'received' })
}
