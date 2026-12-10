import { describe, expect, it } from 'vitest'
import { stripWakePhrase } from '../src/renderer/core/wakePhrase'

describe('stripWakePhrase', () => {
  it('drops a bare wake phrase entirely', () => {
    for (const t of ['Hey Jarvis', 'hey jarvis.', 'Hey, Jarvis!', 'Jarvis', '  ok jarvis  ', 'Hey Jarvis hey Jarvis', 'Hey Friday', 'friday.']) expect(stripWakePhrase(t)).toBe('')
  })

  it('keeps the command after the wake phrase', () => {
    expect(stripWakePhrase('Hey Jarvis, open Chrome')).toBe('open Chrome')
    expect(stripWakePhrase('Jarvis what time is it')).toBe('what time is it')
    expect(stripWakePhrase('Hey Friday, open Chrome')).toBe('open Chrome')
    expect(stripWakePhrase('Friday what time is it')).toBe('what time is it')
  })

  it('leaves ordinary commands alone, including ones that mention Jarvis later', () => {
    expect(stripWakePhrase('open my browser')).toBe('open my browser')
    expect(stripWakePhrase('tell me about the Jarvis project')).toBe('tell me about the Jarvis project')
    expect(stripWakePhrase('Jarvisville weather')).toBe('Jarvisville weather')
    expect(stripWakePhrase('Fridays are slow')).toBe('Fridays are slow')
    expect(stripWakePhrase('what are we doing on Friday')).toBe('what are we doing on Friday')
  })
})
