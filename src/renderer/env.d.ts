/// <reference types="vite/client" />
import type { JarvisApi } from '../preload'

declare global {
  interface Window {
    jarvis: JarvisApi
  }
}
