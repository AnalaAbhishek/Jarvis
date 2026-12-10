export interface GreetingContext {
  now: Date
  /** How to address the user ("sir", "ma'am", a name). */
  address: string
  /** Whether the brain link is up. We never claim systems are online when they are not. */
  brainOnline: boolean
  /** Picks among variants; pass a fixed value in tests. */
  pick?: number
}

type Part = 'morning' | 'afternoon' | 'evening' | 'late'

export function partOfDay(d: Date): Part {
  const h = d.getHours()
  if (h >= 5 && h < 12) return 'morning'
  if (h >= 12 && h < 17) return 'afternoon'
  if (h >= 17 && h < 22) return 'evening'
  return 'late'
}

const OPENERS: Record<Part, string[]> = {
  morning: ['Good morning, {a}.', 'Good morning, {a}. Welcome back.', 'Morning, {a}. Coffee first, or straight to chaos?'],
  afternoon: ['Good afternoon, {a}.', 'Good afternoon, {a}. Welcome back.', 'Afternoon, {a}. Still standing. Good.'],
  evening: ['Good evening, {a}.', 'Good evening, {a}. Welcome back.', 'Evening, {a}. Back for round two?'],
  late: ["You're up late, {a}.", 'Good evening, {a}. Burning the midnight oil?', "It's late, {a}. Sleep is free, you know. Just saying."]
}

const ONLINE = ['At your service.', 'All systems are online.', 'How may I help?', 'Ready when you are.', 'Go on, impress me.', 'So, what are we up to?']
const OFFLINE = ["I'm awake, though my brain link is offline.", 'I can hear you, but my brain link is offline for now.', 'Awake, but my brain link is offline. Awkward.']

/** Fast local greeting, no LLM round trip. Only states things that are true. */
export function greeting(ctx: GreetingContext): string {
  const k = ctx.pick ?? Math.floor(Math.random() * 1000)
  const openers = OPENERS[partOfDay(ctx.now)]
  const tail = ctx.brainOnline ? ONLINE : OFFLINE
  const open = openers[k % openers.length].replace('{a}', ctx.address)
  return `${open} ${tail[k % tail.length]}`
}
