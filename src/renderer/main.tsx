import { createRoot } from 'react-dom/client'
import { App } from './hud/App'
import { installDevStub } from './devStub'
import './ui/hud.css'
import './centre/centre.css'

installDevStub()
createRoot(document.getElementById('root')!).render(<App />)
