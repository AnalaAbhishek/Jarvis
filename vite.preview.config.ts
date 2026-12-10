import { resolve } from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

/** Plain-browser preview of the renderer (uses the dev stub instead of Electron). */
export default defineConfig({
  root: 'src/renderer',
  resolve: { alias: { '@shared': resolve('src/shared') } },
  plugins: [react()],
  server: { port: 5174, strictPort: true, fs: { allow: [resolve('.')] } }
})
