import { describe, expect, it } from 'vitest'
import { base64ToFloat32, int16ToBase64 } from '../src/renderer/audio/liveAudio'

describe('live audio framing', () => {
  it('round-trips 16-bit PCM through base64 (little-endian, signed)', () => {
    const pcm = new Int16Array([0, 1, -1, 32767, -32768, 1234])
    const back = base64ToFloat32(int16ToBase64(pcm))
    expect(Array.from(back, (v) => Math.round(v * 32768))).toEqual([0, 1, -1, 32767, -32768, 1234])
  })

  it('handles frames bigger than one String.fromCharCode batch', () => {
    const pcm = new Int16Array(40000).map((_, i) => (i % 2000) - 1000)
    expect(base64ToFloat32(int16ToBase64(pcm)).length).toBe(40000)
  })
})
