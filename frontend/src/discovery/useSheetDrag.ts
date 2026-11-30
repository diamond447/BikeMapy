import { useEffect, useRef, type RefObject } from 'react'

import { sheetHeightCss, snapSheet, type SheetPosition } from './sheet'

const DRAG_THRESHOLD_PX = 6
const MOBILE_MAX_WIDTH = 700

/**
 * Lets the phone bottom sheet be dragged by any element marked `data-sheet-handle`:
 * the sheet follows the finger and settles on the nearest position (or the next one on
 * a flick). A touch that does not move stays a tap, so handle buttons keep working.
 */
export function useSheetDrag(
  shellNode: RefObject<HTMLElement | null>,
  sheetNode: RefObject<HTMLElement | null>,
  position: SheetPosition,
  onSettle: (position: SheetPosition) => void,
) {
  const positionRef = useRef(position)
  const onSettleRef = useRef(onSettle)
  useEffect(() => {
    positionRef.current = position
    onSettleRef.current = onSettle
  })

  useEffect(() => {
    const sheet = sheetNode.current
    const shell = shellNode.current
    if (!sheet || !shell) return
    let drag: {
      pointerId: number
      startY: number
      startHeight: number
      start: SheetPosition
      lastY: number
      lastTime: number
      velocity: number
      moved: boolean
    } | null = null
    // The click that follows a drag must not also toggle the sheet.
    let suppressClickUntil = 0

    const onPointerDown = (event: PointerEvent) => {
      if (window.innerWidth > MOBILE_MAX_WIDTH || event.button !== 0) return
      const target = event.target as Element | null
      const handle = target?.closest('[data-sheet-handle]')
      if (!handle || !sheet.contains(handle)) return
      // Controls inside a draggable bar (back, close, …) stay plain buttons.
      const control = target?.closest('button, a, input, select, textarea, label')
      if (control && control !== handle && handle.contains(control)) return
      drag = {
        pointerId: event.pointerId,
        startY: event.clientY,
        startHeight: sheet.getBoundingClientRect().height,
        start: positionRef.current,
        lastY: event.clientY,
        lastTime: event.timeStamp,
        velocity: 0,
        moved: false,
      }
    }

    const onPointerMove = (event: PointerEvent) => {
      if (!drag || event.pointerId !== drag.pointerId) return
      const dy = event.clientY - drag.startY
      if (!drag.moved) {
        if (Math.abs(dy) < DRAG_THRESHOLD_PX) return
        drag.moved = true
        shell.setAttribute('data-sheet-dragging', 'true')
      }
      event.preventDefault()
      const elapsed = Math.max(1, event.timeStamp - drag.lastTime)
      // Growth of the sheet: a finger moving up makes it taller.
      drag.velocity = (drag.lastY - event.clientY) / elapsed
      drag.lastY = event.clientY
      drag.lastTime = event.timeStamp
      const height = Math.min(Math.max(drag.startHeight - dy, 56), window.innerHeight * 0.92)
      shell.style.setProperty('--mobile-sheet-height', `${height}px`)
    }

    const finish = (event: PointerEvent) => {
      if (!drag || event.pointerId !== drag.pointerId) return
      const current = drag
      drag = null
      if (!current.moved) return
      suppressClickUntil = event.timeStamp + 400
      shell.removeAttribute('data-sheet-dragging')
      const height = sheet.getBoundingClientRect().height
      const next =
        event.type === 'pointercancel'
          ? current.start
          : snapSheet(height, current.velocity, window.innerHeight)
      // React only rewrites the variable when the position changes, so set it here too.
      shell.style.setProperty('--mobile-sheet-height', sheetHeightCss(next))
      onSettleRef.current(next)
    }

    const onClick = (event: MouseEvent) => {
      if (event.timeStamp > suppressClickUntil) return
      suppressClickUntil = 0
      event.preventDefault()
      event.stopPropagation()
    }

    sheet.addEventListener('pointerdown', onPointerDown)
    // The finger soon leaves the sheet's top edge, so movement is followed on the window.
    window.addEventListener('pointermove', onPointerMove, { passive: false })
    window.addEventListener('pointerup', finish)
    window.addEventListener('pointercancel', finish)
    sheet.addEventListener('click', onClick, true)
    return () => {
      sheet.removeEventListener('pointerdown', onPointerDown)
      window.removeEventListener('pointermove', onPointerMove)
      window.removeEventListener('pointerup', finish)
      window.removeEventListener('pointercancel', finish)
      sheet.removeEventListener('click', onClick, true)
    }
  }, [sheetNode, shellNode])
}
