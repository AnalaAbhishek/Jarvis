import { ORB_PX, type Corner } from '../shared/types'

export const MARGIN = 16

export interface Rect {
  x: number
  y: number
  width: number
  height: number
}

/** Corner-anchored rectangle for the orb. */
export function orbBounds(corner: Corner, work: Rect): Rect {
  const right = corner.endsWith('right')
  const bottom = corner.startsWith('bottom')
  return {
    width: ORB_PX,
    height: ORB_PX,
    x: right ? work.x + work.width - ORB_PX - MARGIN : work.x + MARGIN,
    y: bottom ? work.y + work.height - ORB_PX - MARGIN : work.y + MARGIN
  }
}

/** Nearest corner of the work area to the centre of a window rectangle. */
export function nearestCorner(win: Rect, work: Rect): Corner {
  const cx = win.x + win.width / 2
  const cy = win.y + win.height / 2
  const right = cx > work.x + work.width / 2
  const bottom = cy > work.y + work.height / 2
  return `${bottom ? 'bottom' : 'top'}-${right ? 'right' : 'left'}` as Corner
}
