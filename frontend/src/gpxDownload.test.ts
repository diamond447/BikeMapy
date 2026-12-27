import { afterEach, describe, expect, it, vi } from 'vitest'
import { downloadGpx, withRouteName } from './gpxDownload'

afterEach(() => vi.restoreAllMocks())

describe('GPX download', () => {
  it('replaces the generic name and leaves other names alone', () => {
    const gpx = '<gpx><wpt><name>Start</name></wpt><trk><name>export</name></trk></gpx>'
    expect(withRouteName(gpx, 'Brno & okolí <3 $&')).toBe(
      '<gpx><wpt><name>Start</name></wpt><trk><name>Brno &amp; okolí &lt;3 $&amp;</name></trk></gpx>',
    )
  })

  it('saves under the title, and the original file when the fetch fails', async () => {
    const saved: string[][] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      saved.push([this.href, this.download])
    })
    URL.createObjectURL = vi.fn(() => 'blob:gpx')
    URL.revokeObjectURL = vi.fn()
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(new Response('<name>export</name>'))
    await downloadGpx('https://api.example.test/a.gpx', 'Okruh: Brno/Vír')
    vi.spyOn(globalThis, 'fetch').mockRejectedValueOnce(new TypeError('offline'))
    await downloadGpx('https://api.example.test/a.gpx', 'Okruh')
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(new Response('{}', { status: 404 }))
    expect(await downloadGpx('https://api.example.test/a.gpx', 'Okruh')).toBe(false)
    expect(saved).toEqual([
      ['blob:gpx', 'Okruh Brno Vír.gpx'],
      ['https://api.example.test/a.gpx', ''],
    ])
  })
})
