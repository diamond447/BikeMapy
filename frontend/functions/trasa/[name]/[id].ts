import { routePage } from '../../catalogue'
import type { PagesContext } from '../../types'

export function onRequestGet(context: PagesContext): Promise<Response> {
  return routePage(context, context.params?.id)
}
