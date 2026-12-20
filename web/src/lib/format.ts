/** Display text for any cell value: em dash for missing, JSON for objects. */
export const showValue = (value: unknown): string =>
  value === null || value === undefined ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value)
