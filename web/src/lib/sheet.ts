import { createContext, useContext, type ReactNode } from 'react'

export interface SheetApi {
  /** Show content in the one shared sheet; replaces (never stacks on) an open sheet. */
  open: (title: string, body: ReactNode) => void
  close: () => void
}

export const SheetContext = createContext<SheetApi | null>(null)

export function useSheet(): SheetApi {
  const api = useContext(SheetContext)
  if (!api) throw new Error('useSheet must be used inside <SheetProvider>')
  return api
}
