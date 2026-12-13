import { app, BrowserWindow, dialog, shell, globalShortcut, ipcMain, Menu, nativeImage, screen, session, systemPreferences, Tray, powerMonitor } from 'electron'
import { validatePatch } from '../shared/settingsPatch'
import { join } from 'node:path'
import { BrainSupervisor, readToken, type BrainStatus } from './brain'
import { nearestCorner, orbBounds, type Rect } from './geometry'
import { Listener } from './listen'
import { loadSettings, saveSettings } from './settings'
import { Speech } from './speech'
import { sysInfo } from './sysinfo'
import { Updater, type UpdateState } from './updater'
import { REPO_URL } from '../shared/project'
import { GLASS_H, GLASS_W, PRIVACY_PANES, type Corner, type PrivacyPane, type Settings, type SizeMode } from '../shared/types'

const WAKE_KEY = 'CommandOrControl+Alt+J'
/** Emergency stop: severs the brain's network, clears memory, stops speech and the microphone. */
const KILL_KEY = 'CommandOrControl+Alt+Shift+K'

let win: BrowserWindow | null = null
let tray: Tray | null = null
let settings: Settings
let speech: Speech
let listener: Listener
let brainStatus: BrainStatus = { phase: 'starting' }
let previousVersion: string | null = null
const updater = new Updater(
  () => settings.autoUpdate,
  (s: UpdateState) => {
    if (s.phase === 'error') console.error('[update]', s.detail)
    rebuildTray()
  }
)

function updateItems(): Electron.MenuItemConstructorOptions[] {
  const s = updater.state
  const items: Electron.MenuItemConstructorOptions[] = []
  if (s.phase === 'ready') items.push({ label: `Restart to update to ${s.version}`, click: () => updater.installAndRestart() })
  else if (s.phase === 'checking') items.push({ label: 'Checking for updates…', enabled: false })
  else if (s.phase === 'downloading') items.push({ label: `Downloading ${s.version}…`, enabled: false })
  else items.push({ label: 'Check for updates', enabled: !!Updater.bundlePath(), click: () => void updater.check(true) })
  if (s.phase === 'idle' || s.phase === 'error' || s.phase === 'off') items.push({ label: s.detail.length > 60 ? `${s.detail.slice(0, 57)}…` : s.detail, enabled: false })
  items.push({
    label: 'Install updates automatically',
    type: 'checkbox',
    checked: settings.autoUpdate,
    click: (item) => {
      settings = { ...settings, autoUpdate: item.checked }
      saveSettings(settings)
      send('hud:settings', settings)
    }
  })
  if (previousVersion) items.push({ label: `Go back to version ${previousVersion}`, click: () => Updater.rollback() })
  return items
}

const brain = new BrainSupervisor((s) => {
  brainStatus = s
  send('brain:status', s)
  trayStatus(s.phase === 'setup' ? 'setting up…' : s.phase === 'failed' ? 'needs attention' : '')
})

const WIN = process.platform === 'win32'

/** Menu-bar text on a Mac; on Windows the tray has an icon and shows the status as its tooltip. */
function trayStatus(note: string): void {
  if (!tray) return
  if (WIN) tray.setToolTip(note ? `FRIDAY · ${note}` : 'FRIDAY')
  else tray.setTitle(note ? `◉ FRIDAY · ${note}` : '◉ FRIDAY')
}
/** Window top-left while the user is dragging the orb; null otherwise. */
let dragOrigin: { x: number; y: number } | null = null
/** Display the HUD is on, so full-screen opens where the orb lives. */
let displayId: number | null = null

const send = (channel: string, ...args: unknown[]): void => win?.webContents.send(channel, ...args)

function currentDisplay(): Electron.Display {
  if (displayId !== null) {
    const d = screen.getAllDisplays().find((x) => x.id === displayId)
    if (d) return d
  }
  return screen.getPrimaryDisplay()
}

const workArea = (): Rect => currentDisplay().workArea

const SETUP_W = 760
const SETUP_H = 660

function applyMode(): void {
  if (!win) return
  if (!settings.setupDone) {
    // First run: an ordinary centred window for the setup screen.
    const wa = currentDisplay().workArea
    win.setIgnoreMouseEvents(false)
    win.setAlwaysOnTop(false)
    win.setBounds({ x: Math.round(wa.x + (wa.width - SETUP_W) / 2), y: Math.round(wa.y + (wa.height - SETUP_H) / 2), width: SETUP_W, height: SETUP_H })
    win.show()
    win.focus()
    send('hud:window', { size: settings.size, corner: settings.corner })
    return
  }
  if (settings.size === 'full' && settings.hudStyle === 'glass') {
    // The small glass panel: top centre of the screen, just under the menu bar.
    const wa = currentDisplay().workArea
    win.setIgnoreMouseEvents(false)
    win.setAlwaysOnTop(true, 'floating')
    win.setBounds({ x: Math.round(wa.x + (wa.width - GLASS_W) / 2), y: wa.y + 8, width: GLASS_W, height: GLASS_H }, true)
    win.show()
    win.focus()
  } else if (settings.size === 'full') {
    // Fill the usable area only: the macOS menu bar and the Dock stay visible and clickable.
    const d = currentDisplay()
    win.setIgnoreMouseEvents(false)
    win.setAlwaysOnTop(true, 'floating')
    win.setBounds(d.workArea)
    win.show()
    win.focus()
  } else {
    win.setAlwaysOnTop(true, 'floating')
    win.setBounds(orbBounds(settings.corner, workArea()), true)
    win.showInactive()
  }
  send('hud:window', { size: settings.size, corner: settings.corner })
  rebuildTray()
}

function setSize(size: SizeMode): void {
  if (settings.size === size) return
  if (size === 'full' && win) displayId = screen.getDisplayMatching(win.getBounds()).id
  settings = { ...settings, size }
  saveSettings(settings)
  applyMode()
}

function setCorner(corner: Corner): void {
  settings = { ...settings, corner }
  saveSettings(settings)
  if (settings.size === 'orb') applyMode()
  else rebuildTray()
}

function rebuildTray(): void {
  if (!tray) return
  tray.setContextMenu(
    Menu.buildFromTemplate([
      { label: 'Wake / sleep', accelerator: WAKE_KEY, click: () => send('hud:toggle-wake') },
      { type: 'separator' },
      {
        label: 'Stay full-screen when idle',
        type: 'checkbox',
        checked: settings.sleepSize === 'full',
        click: (item) => {
          settings = { ...settings, sleepSize: item.checked ? 'full' : 'orb' }
          saveSettings(settings)
          send('hud:settings', settings)
        }
      },
      {
        label: 'Look when awake',
        submenu: ([['glass', 'Glass panel'], ['centre', 'Command centre'], ['reactor', 'Classic reactor']] as const).map(([id, label]) => ({
          label,
          type: 'radio' as const,
          checked: settings.hudStyle === id,
          click: () => {
            settings = { ...settings, hudStyle: id }
            saveSettings(settings)
            send('hud:settings', settings)
            if (settings.size === 'full') applyMode()
          }
        }))
      },
      {
        label: 'Speak replies aloud',
        type: 'checkbox',
        checked: settings.voiceOutput,
        click: (item) => {
          settings = { ...settings, voiceOutput: item.checked }
          saveSettings(settings)
          if (!item.checked) speech.stop()
          send('hud:settings', settings)
        }
      },
      {
        label: 'Orb corner',
        submenu: (['top-left', 'top-right', 'bottom-left', 'bottom-right'] as Corner[]).map((c) => ({
          label: c,
          type: 'radio',
          checked: settings.corner === c,
          click: () => setCorner(c)
        }))
      },
      { type: 'separator' },
      { label: 'KILL SWITCH', accelerator: KILL_KEY, click: () => void emergencyStop() },
      { type: 'separator' },
      { label: `FRIDAY ${app.getVersion()}`, enabled: false },
      ...updateItems(),
      { type: 'separator' },
      { label: 'Quit FRIDAY', role: 'quit' }
    ])
  )
}

async function emergencyStop(): Promise<void> {
  speech.stop()
  listener.command('stop')
  send('hud:killed')
  await brain.kill()
}

function createWindow(): void {
  const b = orbBounds(settings.corner, screen.getPrimaryDisplay().workArea)
  win = new BrowserWindow({
    ...b,
    title: 'FRIDAY',
    show: false,
    frame: false,
    transparent: true,
    resizable: false,
    fullscreenable: false,
    hasShadow: false,
    backgroundColor: '#00000000',
    webPreferences: { preload: join(__dirname, '../preload/index.js'), contextIsolation: true, sandbox: true }
  })
  win.setAlwaysOnTop(true, 'floating')
  win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })
  win.once('ready-to-show', () => applyMode())
  win.on('closed', () => (win = null))
  win.webContents.on('console-message', (e) => console.log('[renderer]', e.message))
  win.webContents.on('did-finish-load', () => send('hud:window', { size: settings.size, corner: settings.corner }))

  if (process.env['ELECTRON_RENDERER_URL']) win.loadURL(process.env['ELECTRON_RENDERER_URL'])
  else win.loadFile(join(__dirname, '../renderer/index.html'))
}

function wireSession(): void {
  const ses = session.defaultSession
  // Only our own page may use the microphone (clap wake, speech, conversation).
  ses.setPermissionRequestHandler((wc, permission, cb) => cb(permission === 'media' && wc === win?.webContents))
  ses.setPermissionCheckHandler((wc, permission) => permission === 'media' && wc === win?.webContents)
  if (app.isPackaged) {
    ses.webRequest.onHeadersReceived((details, cb) => {
      cb({
        responseHeaders: {
          ...details.responseHeaders,
          'Content-Security-Policy': [
            "default-src 'self'; script-src 'self' 'wasm-unsafe-eval' blob:; style-src 'self' 'unsafe-inline'; connect-src 'self' ws://127.0.0.1:8765; img-src 'self' data:; worker-src 'self' blob:"
          ]
        }
      })
    })
  }
}

function wireIpc(): void {
  ipcMain.handle('brain:status', () => brainStatus)
  ipcMain.handle('presence:state', () => ({ idle: powerMonitor.getSystemIdleTime(), locked: powerMonitor.getSystemIdleState(1) === 'locked' }))
  ipcMain.handle('app:info', () => ({ version: app.getVersion(), packaged: app.isPackaged, inApplications: app.isPackaged && !WIN ? app.isInApplicationsFolder() : true, platform: process.platform }))
  ipcMain.handle('app:move-to-applications', () => {
    if (WIN || !app.isPackaged || app.isInApplicationsFolder()) return true
    try {
      return app.moveToApplicationsFolder() // relaunches from /Applications on success
    } catch (e) {
      console.error('[move]', (e as Error).message)
      return false
    }
  })
  // Windows: pick a contacts file to import. Only the chosen path goes back; the brain reads and checks the file itself.
  ipcMain.handle('contacts:pick', async () => {
    const r = await dialog.showOpenDialog({ title: 'Import contacts', filters: [{ name: 'Contacts (vCard)', extensions: ['vcf', 'vcard'] }], properties: ['openFile'] })
    return r.canceled ? null : r.filePaths[0] ?? null
  })
  ipcMain.on('app:open-privacy', (_e, pane: PrivacyPane) => {
    if (!PRIVACY_PANES.includes(pane)) return
    if (WIN) {
      // Windows only asks about the microphone; the rest has no Windows setting to open.
      if (pane === 'microphone') void shell.openExternal('ms-settings:privacy-microphone')
      return
    }
    const anchor = { microphone: 'Privacy_Microphone', speech: 'Privacy_SpeechRecognition', accessibility: 'Privacy_Accessibility', automation: 'Privacy_Automation', contacts: 'Privacy_Contacts' }[pane]
    void shell.openExternal(`x-apple.systempreferences:com.apple.preference.security?${anchor}`)
  })
  // Only these pages may be opened from the app (key sign-up pages and the project page): nothing a web page could inject.
  ipcMain.on('app:open-link', (_e, which: string) => {
    const url = { gemini: 'https://aistudio.google.com/apikey', fish: 'https://fish.audio/app/api-keys/', project: REPO_URL }[which]
    if (url) void shell.openExternal(url)
  })
  ipcMain.on('brain:retry', () => void brain.ensure())
  ipcMain.handle('settings:set', (_e, input: unknown) => {
    const v = validatePatch(input)
    if (!v.ok) return v
    const before = settings
    settings = { ...settings, ...v.patch }
    saveSettings(settings)
    send('hud:settings', settings)
    if (v.patch.hudStyle && v.patch.hudStyle !== before.hudStyle && settings.size === 'full') applyMode()
    if (v.patch.setupDone !== undefined && v.patch.setupDone !== before.setupDone) {
      settings = { ...settings, size: 'orb' }
      saveSettings(settings)
      applyMode()
    }
    if (v.patch.startAtLogin !== undefined) applyLoginItem()
    rebuildTray()
    return { ok: true, reason: 'Saved' }
  })
  ipcMain.handle('hud:get-state', () => ({ settings, window: { size: settings.size, corner: settings.corner } }))
  ipcMain.on('hud:set-size', (_e, size: SizeMode) => (size === 'orb' || size === 'full') && setSize(size))
  ipcMain.on('hud:ignore-mouse', (_e, ignore: boolean) => win?.setIgnoreMouseEvents(settings.size === 'full' ? false : ignore, { forward: true }))

  ipcMain.on('hud:drag-start', () => {
    if (win && settings.size === 'orb') dragOrigin = { x: win.getBounds().x, y: win.getBounds().y }
  })
  ipcMain.on('hud:drag-by', (_e, dx: number, dy: number) => {
    if (!win || !dragOrigin) return
    win.setPosition(Math.round(dragOrigin.x + dx), Math.round(dragOrigin.y + dy))
  })
  ipcMain.on('hud:drag-end', () => {
    if (!win || !dragOrigin) return
    dragOrigin = null
    displayId = screen.getDisplayMatching(win.getBounds()).id
    setCorner(nearestCorner(win.getBounds(), workArea()))
  })

  // Voice output is off unless the owner turns it on in the menu-bar item: refuse here too, not only in the renderer.
  ipcMain.on('speech:speak', (_e, text: string) => settings.voiceOutput && typeof text === 'string' && text.length < 2000 && speech.speak(text))
  ipcMain.on('speech:stop', () => speech.stop())
  ipcMain.handle('speech:render', (_e, text: string) =>
    !settings.voiceOutput ? Promise.reject(new Error('voice output is off')) : typeof text === 'string' && text.length < 2000 ? speech.render(text) : Promise.reject(new Error('bad text'))
  )

  ipcMain.on('voice:cmd', (_e, cmd: string) => (cmd === 'start' || cmd === 'spot' || cmd === 'stop' || cmd === 'status') && listener.command(cmd))
  // A click on a source link is explicit user intent; only web URLs are ever opened.
  ipcMain.on('ui:open-url', (_e, url: string) => {
    try {
      const u = new URL(url)
      if (u.protocol === 'https:' || u.protocol === 'http:') void shell.openExternal(u.toString())
    } catch {
      /* ignore malformed URLs */
    }
  })
  ipcMain.handle('brain:token', () => readToken())
  ipcMain.handle('sys:info', () => sysInfo())
  ipcMain.handle('mic:request', async () => {
    if (process.platform !== 'darwin') return true
    const status = systemPreferences.getMediaAccessStatus('microphone')
    if (status === 'granted') return true
    if (status === 'denied' || status === 'restricted') return false
    return systemPreferences.askForMediaAccess('microphone')
  })

}

/** Open FRIDAY at login (packaged app only: a dev build would register the bare Electron binary). */
function applyLoginItem(): void {
  if (!app.isPackaged) return
  try {
    app.setLoginItemSettings({ openAtLogin: settings.startAtLogin })
  } catch (e) {
    console.error('[login item]', (e as Error).message)
  }
}

/** Opening the lid fires "resume" and then "unlock-screen": one "you're back" per opening. */
let lastPresence = 0
function presence(reason: string): void {
  const now = Date.now()
  if (now - lastPresence < 8000) return
  lastPresence = now
  send('presence:back', reason)
}

app.whenReady().then(() => {
  settings = loadSettings()
  applyLoginItem()
  powerMonitor.on('unlock-screen', () => presence('unlock'))
  powerMonitor.on('resume', () => presence('resume'))
  speech = new Speech(settings.voice, () => send('speech:end'))
  app.dock?.hide()
  wireSession()
  wireIpc()
  listener = new Listener((e) => send('voice:event', e))
  createWindow()
  void brain.ensure()

  tray = new Tray(WIN ? nativeImage.createFromPath(join(app.getAppPath(), 'resources', 'tray.png')) : nativeImage.createEmpty())
  trayStatus(brainStatus.phase === 'setup' ? 'setting up…' : '')
  if (WIN) tray.on('click', () => tray?.popUpContextMenu()) // Windows opens tray menus on right-click only by default
  rebuildTray()
  globalShortcut.register(WAKE_KEY, () => send('hud:toggle-wake'))
  globalShortcut.register(KILL_KEY, () => void emergencyStop())
  updater.start()
  void Updater.previousVersion().then((v) => {
    previousVersion = v
    rebuildTray()
  })
  selfSnapshot()
})

/** Test aid: `--snapshot=/path/out.png` wakes FRIDAY and saves its own window to a PNG (no screen-recording permission needed). */
function selfSnapshot(): void {
  const arg = process.argv.find((a) => a.startsWith('--snapshot='))
  if (!arg) return
  const out = arg.slice('--snapshot='.length)
  const delay = Number(process.argv.find((a) => a.startsWith('--snapshot-delay='))?.split('=')[1] ?? 14000)
  setTimeout(() => send('hud:toggle-wake'), 6000)
  const mode = process.argv.find((a) => a.startsWith('--snapshot-mode='))?.split('=')[1]
  if (mode) setTimeout(() => send('hud:debug-mode', mode), 11000)
  setTimeout(async () => {
    try {
      const img = await win?.webContents.capturePage()
      if (img) (await import('node:fs')).writeFileSync(out, img.toPNG())
      console.log('[snapshot] saved', out, img?.getSize())
    } catch (e) {
      console.error('[snapshot] failed', (e as Error).message)
    }
  }, delay)
}

app.on('will-quit', () => {
  globalShortcut.unregisterAll()
  speech?.stop()
  listener?.stop()
  brain.stop()
  updater.stop()
})
app.on('window-all-closed', () => app.quit())
