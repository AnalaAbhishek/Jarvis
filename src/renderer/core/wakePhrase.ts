// "hey Friday" wakes FRIDAY (the old "hey jarvis" still works if typed or spoken after waking); it is not a command. Speech recognition still transcribes it, often with punctuation
// ("Hey, Jarvis." / "Jarvis,"), so it is removed from the start of spoken commands before they reach the brain.
const LEAD = /^\s*(?:(?:hey|hi|hello|ok|okay)[\s,]+)?(?:jarvis|friday)\b[\s,.!?:;-]*/i

/** The spoken command without a leading wake phrase. An empty string means nothing was asked. */
export function stripWakePhrase(text: string): string {
  let out = text
  for (let i = 0; i < 3 && LEAD.test(out); i++) out = out.replace(LEAD, '')
  return out.trim()
}
