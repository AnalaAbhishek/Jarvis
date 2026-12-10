import { useState } from 'react'
import type { Controller, HudView } from '../core/controller'
import './glass.css'

const LABEL: Record<HudView['state'], string> = { STANDBY: 'Asleep', LISTENING: 'Listening', PROCESSING: 'Working', SPEAKING: 'Replying', ERROR: 'Error' }

/** The small glass panel shown while FRIDAY is awake: what it heard, what it did, and a command line. Text only, no voice. */
export function GlassHud({ view, ctl, inputRef }: { view: HudView; ctl: Controller; inputRef: React.RefObject<HTMLTextAreaElement | null> }): React.JSX.Element {
  const [text, setText] = useState('')
  const send = (): void => {
    if (ctl.submit(text)) setText('')
  }
  const listening = view.voice.status === 'listening'
  const steps = view.steps.slice(-3)
  const strong = view.confirm?.tier === 'STRONG'
  return (
    <div className="glass-wrap">
      <section className={`glass-hud st-${view.state}`} aria-label="FRIDAY">
        <header className="g-head">
          <span className="g-dot" aria-hidden="true" />
          <span className="g-name">FRIDAY</span>
          <span className="g-state" aria-live="polite">{LABEL[view.state]}</span>
          <span className="g-flex" />
          {listening && <span className="g-pill live" title="The microphone is listening for your command">mic on</span>}
          {view.voiceWake === 'on' && <span className="g-pill" title='Listening only for "Hey Friday" on this Mac (on-device speech recognition)'>hey friday</span>}
          {view.brain === 'OFFLINE' && <span className="g-pill bad">brain offline</span>}
          <button className="g-btn" onClick={() => ctl.minimize()} aria-label="Shrink to the corner orb" title="Shrink (stay awake)">–</button>
          <button className="g-btn" onClick={() => ctl.sleep()} aria-label="Sleep" title="Sleep (Esc)">×</button>
        </header>

        <div className="g-body">
          {view.voice.heard && <p className="g-heard">“{view.voice.heard}”</p>}
          {view.kill.active ? (
            <div className="g-banner bad">
              Kill switch active. Network cut, nothing runs.
              <button className="g-chip" onClick={() => ctl.resetKill()}>Re-enable (Touch ID)</button>
            </div>
          ) : view.lock.required && view.lock.locked ? (
            <div className="g-banner">
              Locked.
              <button className="g-chip" onClick={() => ctl.unlock()}>Unlock (Touch ID)</button>
            </div>
          ) : view.confirm ? (
            <div className="g-banner warn">
              <span>{view.confirm.summary}</span>
              <span className="g-row">
                <button className="g-chip" onClick={() => ctl.answerConfirm(false)}>Deny</button>
                <button className="g-chip go" onClick={() => ctl.answerConfirm(true)}>{strong ? 'Touch ID' : 'Allow'}</button>
              </span>
            </div>
          ) : view.response ? (
            <p className={`g-reply ${view.response.ok ? '' : 'bad'}`}>{view.response.text}</p>
          ) : (
            <p className="g-hint">{listening ? 'Listening… say your command.' : 'Say “Hey Friday”, double-clap, or type below.'}</p>
          )}
          {steps.length > 0 && (
            <ul className="g-steps" aria-label="What FRIDAY is doing">
              {steps.map((s) => (
                <li key={s.id} className={s.status}>
                  <span aria-hidden="true">{s.status === 'done' ? '✓' : s.status === 'failed' ? '✗' : '…'}</span> {s.name}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="g-input">
          <textarea
            ref={inputRef}
            value={text}
            rows={1}
            placeholder="Type a command…"
            aria-label="Command"
            spellCheck={false}
            onChange={(e) => {
              setText(e.target.value)
              ctl.touch()
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                send()
              }
            }}
          />
          <button className="g-send" onClick={send} disabled={!text.trim() || view.state === 'PROCESSING'} aria-label="Send">↵</button>
        </div>
        <footer className="g-foot">{view.net.provider ? `model: ${view.net.provider}` : 'no model'} · replies are text only</footer>
      </section>
    </div>
  )
}
