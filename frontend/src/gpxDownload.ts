const escapeXml = (text: string) =>
  text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')

/** Mapy.com names every export "export"; navigation apps list tracks by that name. */
export const withRouteName = (gpx: string, title: string) =>
  gpx.replaceAll('<name>export</name>', () => `<name>${escapeXml(title)}</name>`)

const fileName = (title: string) =>
  `${title
    .replace(/[\\/:*?"<>|]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 100)}.gpx`

/**
 * Save the GPX named after the route; the plain file when reading it fails. False when the
 * server refuses it: following the link would swap the map for its bare error answer.
 */
export async function downloadGpx(url: string, title: string): Promise<boolean> {
  const link = document.createElement('a')
  link.download = ''
  link.href = url
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(15_000) })
    if (!response.ok) return false
    const gpx = withRouteName(await response.text(), title)
    link.href = URL.createObjectURL(new Blob([gpx], { type: 'application/gpx+xml' }))
    link.download = fileName(title)
  } catch {
    // The link still points to the original file.
  }
  link.click()
  if (link.href.startsWith('blob:')) setTimeout(() => URL.revokeObjectURL(link.href), 60_000)
  return true
}
