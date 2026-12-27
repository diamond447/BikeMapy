import { expect, it } from 'vitest'

import { forumNames } from './RouteDetailParts'

const sources = (...urls: string[]) =>
  ({ sources: [{ posts: urls.map((url) => ({ url })) }] }) as Parameters<typeof forumNames>[0]

it('names the forum each post is on', () => {
  const old = 'https://www.bike-forum.cz/forum/trasy?p=1'
  const moved = 'https://www.mtbiker.cz/forum/trasy/p1'
  expect(forumNames(sources(old))).toBe('Bike-Forum')
  expect(forumNames(sources(moved, moved))).toBe('MTBiker')
  expect(forumNames(sources(old, moved))).toBe('Bike-Forum, MTBiker')
  expect(forumNames({ sources: [] })).toBe('Bike-Forum')
})
