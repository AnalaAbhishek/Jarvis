import type { Controller, HudView } from '../core/controller'
import { CloseIcon } from './icons'

interface ResearchItem { title: string; url: string; snippet: string }
interface FileItem { name: string; path: string; dir: boolean; bytes: number | null }

const host = (u: string): string => {
  try {
    return new URL(u).hostname.replace(/^www\./, '')
  } catch {
    return u
  }
}
const size = (b: number | null): string => (b === null ? '' : b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(0)} KB` : `${(b / 1048576).toFixed(1)} MB`)

/** The one contextual workspace: slides in from the left, shows real data for the current mode, dismissible. */
export function Workspace({ view, ctl }: { view: HudView; ctl: Controller }): React.JSX.Element | null {
  const w = view.workspace
  const mode = view.mode
  const show = (w && (mode === 'research' || mode === 'files' || mode === 'coding')) || mode === 'automation'
  if (!show) return null
  const title = mode === 'automation' ? 'AUTOMATION · LIVE STEPS' : `${mode.toUpperCase()} · ${w?.title ?? ''}`
  return (
    <section className="workspace" aria-label={`${mode} workspace`}>
      <header>
        <span className="ttl">{title}</span>
        <button className="icon-btn" onClick={() => ctl.closeWorkspace()} aria-label="Close workspace">
          <CloseIcon />
        </button>
      </header>
      <div className="body">
        {mode === 'automation' && (
          view.steps.length === 0 ? (
            <p className="muted">No task is running. When FRIDAY carries out a multi-step request, each real step appears here and as a node on the outer ring.</p>
          ) : (
            <ol className="steps">
              {view.steps.map((s) => (
                <li key={s.id} className={s.status}>
                  <span className="mark" aria-hidden="true">{s.status === 'done' ? '✓' : s.status === 'failed' ? '✕' : '…'}</span>
                  <span>{s.name}</span>
                  <em>{s.status.toUpperCase()}</em>
                </li>
              ))}
            </ol>
          )
        )}
        {mode === 'research' && w?.kind === 'research' && (
          <ul className="results">
            {(w.items as ResearchItem[]).map((r) => (
              <li key={r.url}>
                <button className="link" onClick={() => window.jarvis.openUrl(r.url)} title={`Open ${r.url} in your browser`}>{r.title}</button>
                <div className="src">{host(r.url)}</div>
                <p>{r.snippet}</p>
              </li>
            ))}
            {w.items.length === 0 && <li className="muted">No results.</li>}
          </ul>
        )}
        {mode === 'research' && w?.kind !== 'research' && <p className="muted">Ask FRIDAY to look something up. Search results and their sources appear here.</p>}
        {mode === 'files' && w?.kind === 'files' && (
          <>
            {w.error && <p className="err">{w.error}</p>}
            <ul className="files">
              {w.parent && (
                <li>
                  <button className="row" onClick={() => ctl.browse(w.parent!)}>↰ ..</button>
                </li>
              )}
              {(w.items as FileItem[]).map((f) => (
                <li key={f.path}>
                  <button className="row" onClick={() => (f.dir ? ctl.browse(f.path) : ctl.openPath(f.path))} title={f.dir ? 'Open folder' : 'Open file (asks for confirmation)'}>
                    <span>{f.dir ? '▸' : '·'} {f.name}</span>
                    <em>{size(f.bytes)}</em>
                  </button>
                </li>
              ))}
            </ul>
          </>
        )}
        {mode === 'coding' && w?.kind === 'coding' && (
          <>
            {w.error && <p className="err">{w.error}</p>}
            {w.git?.repo && (
              <div className="git">
                <div><b>BRANCH</b> {w.git.branch}</div>
                <div><b>CHANGED</b> {w.git.changed} file{w.git.changed === 1 ? '' : 's'}</div>
                <ul>{w.git.commits.map((c) => <li key={c}>{c}</li>)}</ul>
              </div>
            )}
            {w.git && !w.git.repo && <p className="muted">Not a git repository.</p>}
            <ul className="files">
              {(w.items as string[]).map((n) => <li key={n}><span className="row">{n}</span></li>)}
            </ul>
            <button className="btn" onClick={() => ctl.requestWorkspace('coding', w.title.replace(/^~/, '~'))}>REFRESH</button>
          </>
        )}
      </div>
    </section>
  )
}
