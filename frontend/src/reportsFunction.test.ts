import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { onRequestPost } from '../functions/api/v1/routes/[id]/reports'
import type { PagesEnvironment } from '../functions/types'

const route = '123e4567-e89b-12d3-a456-426614174000'
const report = {
  reason: 'author_removal',
  message: 'Prosím o odebrání mého jména.',
  contact_email: 'rider@example.test',
  turnstile_token: 'token',
  website: '',
}
let files: Map<string, string>
let env: PagesEnvironment

beforeEach(() => {
  files = new Map()
  env = {
    TURNSTILE_SECRET_KEY: 'secret',
    REPORTS: {
      list: ({ limit }) => Promise.resolve({ objects: [...files.keys()].slice(0, limit) }),
      put: (key, value) => {
        if (files.has(key)) return Promise.resolve(null)
        files.set(key, value)
        return Promise.resolve({ key })
      },
    },
  }
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(() => Promise.resolve(Response.json({ success: true }))),
  )
})
afterEach(() => vi.unstubAllGlobals())

function send(body: unknown, id = route, environment = env): Promise<Response> {
  return onRequestPost({
    request: new Request(`https://bikemapy.example.test/api/v1/routes/${id}/reports/`, {
      method: 'POST',
      headers: { 'cf-connecting-ip': '203.0.113.20' },
      body: typeof body === 'string' ? body : JSON.stringify(body),
    }),
    env: environment,
    params: { id },
    next: () => Promise.reject(new Error('not expected')),
  })
}

describe('report function', () => {
  it('stores a report without the token or the address of the sender', async () => {
    expect((await send(report)).status).toBe(201)
    const [[name, content] = ['', '']] = [...files]
    expect(name).toMatch(/^[0-9a-f]{64}\.json$/)
    expect(JSON.parse(content)).toEqual({
      route,
      reason: report.reason,
      message: report.message,
      contact_email: report.contact_email,
      submitted_at: expect.any(String) as string,
    })
    const form = vi.mocked(fetch).mock.calls[0]?.[1]?.body as FormData
    expect(form.get('response')).toBe('token')
    expect(form.get('remoteip')).toBe('203.0.113.20')
  })

  it('takes the same text for the same route once', async () => {
    await send(report)
    const again = await send({ ...report, message: `  ${report.message.toUpperCase()} ` })
    expect(again.status).toBe(409)
    expect(files.size).toBe(1)
  })

  it.each([
    [{ ...report, reason: 'spam' }, 'reason'],
    [{ ...report, message: 'short' }, 'message'],
    [{ ...report, message: 'x'.repeat(5001) }, 'message'],
    [{ ...report, contact_email: 'nobody' }, 'contact_email'],
    [{ ...report, website: 'https://spam.example.test' }, 'detail'],
    ['not json', 'detail'],
    ['null', 'reason'],
  ])('refuses %j', async (body, field) => {
    const response = await send(body)
    expect(response.status).toBe(400)
    expect(await response.json()).toHaveProperty(field)
    expect(fetch).not.toHaveBeenCalled()
    expect(files.size).toBe(0)
  })

  it('refuses an address the administration would refuse, and drops what is not text', async () => {
    for (const contact_email of ['a@b.c', 'jiří@seznam.cz', 'jan@seznam.cz.']) {
      expect((await send({ ...report, contact_email })).status, contact_email).toBe(400)
    }
    expect((await send({ ...report, message: '😀'.repeat(5) })).status).toBe(400)
    expect((await send({ ...report, message: 'Dvě\0 řádky\n textu \ud800' })).status).toBe(201)
    expect(JSON.parse([...files.values()][0]).message).toBe('Dvě řádky\n textu')
  })

  it('refuses a report Turnstile does not confirm', async () => {
    vi.mocked(fetch).mockResolvedValueOnce(Response.json({ success: false }))
    expect((await send(report)).status).toBe(400)
    vi.mocked(fetch).mockRejectedValueOnce(new Error('offline'))
    expect((await send(report)).status).toBe(400)
    expect(files.size).toBe(0)
  })

  it('stops when too many reports wait, on a wrong route and without its bucket', async () => {
    expect((await send(report, 'nope')).status).toBe(404)
    expect((await send('x'.repeat(40_000))).status).toBe(413)
    expect((await send(report, route, {})).status).toBe(503)
    for (let i = 0; i < 200; i += 1) files.set(`${i}.json`, '')
    expect((await send(report)).status).toBe(429)
  })
})
