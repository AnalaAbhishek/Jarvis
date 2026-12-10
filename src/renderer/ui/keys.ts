/** True in the Windows build. Shortcut labels are written the Mac way (⌘⌥J) and shown the Windows way (Ctrl+Alt+J) there. */
export const IS_WIN = typeof navigator !== 'undefined' && /Windows/.test(navigator.userAgent)

export function keys(mac: string): string {
  if (!IS_WIN) return mac
  return mac.replace(/⌘/g, 'Ctrl+').replace(/⌥/g, 'Alt+').replace(/⇧/g, 'Shift+')
}
