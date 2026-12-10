import { defineConfig } from 'vitest/config'
import { resolve } from 'node:path'

const AIRHAND = resolve(process.env.AIRHAND_DIR ?? '../airhand', 'src')

export default defineConfig({
  resolve: { alias: { '@shared': resolve('src/shared'), '@airhand': AIRHAND } },
  server: { fs: { allow: [resolve('.'), AIRHAND] } },
  test: { include: ['tests/**/*.test.ts'] }
})
