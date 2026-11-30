/** The phone bottom sheet that holds the route list and the route detail. */
export type SheetPosition = 'collapsed' | 'half' | 'full'

export const SHEET_ORDER: SheetPosition[] = ['collapsed', 'half', 'full']
/** Enough for the handle and the heading (or the detail's back and close bar). */
export const COLLAPSED_SHEET_PX = 84
const SHEET_SHARE: Record<Exclude<SheetPosition, 'collapsed'>, number> = { half: 0.5, full: 0.82 }
/** A flick faster than this (px per ms) moves one position in its direction. */
const FLICK_SPEED = 0.45

export function sheetHeightCss(position: SheetPosition): string {
  return position === 'collapsed' ? `${COLLAPSED_SHEET_PX}px` : `${SHEET_SHARE[position] * 100}dvh`
}

export function sheetHeightPx(position: SheetPosition, viewportHeight: number): number {
  return position === 'collapsed' ? COLLAPSED_SHEET_PX : SHEET_SHARE[position] * viewportHeight
}

export function nextSheetPosition(position: SheetPosition): SheetPosition {
  return position === 'collapsed' ? 'half' : position === 'half' ? 'full' : 'collapsed'
}

/**
 * Where a dragged sheet settles: a flick goes on to the next position in its direction
 * from where the finger let go, a slow drag to the nearest position. `velocity` is the
 * sheet's growth in px per ms.
 */
export function snapSheet(
  heightPx: number,
  velocity: number,
  viewportHeight: number,
): SheetPosition {
  const heights = SHEET_ORDER.map((position) => sheetHeightPx(position, viewportHeight))
  if (velocity >= FLICK_SPEED) {
    const index = heights.findIndex((height) => height > heightPx)
    return SHEET_ORDER[index === -1 ? SHEET_ORDER.length - 1 : index]
  }
  if (velocity <= -FLICK_SPEED) {
    const below = heights.filter((height) => height < heightPx).length
    return SHEET_ORDER[Math.max(0, below - 1)]
  }
  return SHEET_ORDER.reduce((best, position) =>
    Math.abs(sheetHeightPx(position, viewportHeight) - heightPx) <
    Math.abs(sheetHeightPx(best, viewportHeight) - heightPx)
      ? position
      : best,
  )
}
