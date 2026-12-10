import { resolve } from 'node:path'
import { defineConfig, externalizeDepsPlugin } from 'electron-vite'
import react from '@vitejs/plugin-react'

const alias = { '@shared': resolve('src/shared') }

/** Production builds ship a strict CSP as a meta tag (header-based CSP does not apply to file:// pages). */
const csp = {
  name: 'jarvis-csp',
  apply: 'build' as const,
  transformIndexHtml: (html: string): string =>
    html.replace(
      '<head>',
      `<head>\n    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self' 'wasm-unsafe-eval' blob:; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob: mediastream:; font-src 'self'; connect-src 'self' ws://127.0.0.1:8765 blob: data:; worker-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'none'" />`
    )
}

export default defineConfig({
  main: { resolve: { alias }, plugins: [externalizeDepsPlugin()] },
  preload: { resolve: { alias }, plugins: [externalizeDepsPlugin()] },
  renderer: {
    resolve: { alias },
    plugins: [react(), csp]
  }
})
