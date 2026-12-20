import type { Tone } from '../api/types'

/** Tailwind classes per status tone; colour in views is reserved for these tones. */
export const TONE_CLASSES: Record<Tone, string> = {
  positive: 'bg-emerald-50 text-emerald-700',
  negative: 'bg-rose-50 text-rose-700',
  warning: 'bg-amber-50 text-amber-800',
  neutral: 'bg-slate-100 text-slate-600',
}
