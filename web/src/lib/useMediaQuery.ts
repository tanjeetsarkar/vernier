import { useSyncExternalStore } from 'react'

/** Live `matchMedia` result; false where `matchMedia` is unavailable (SSR, some test envs). */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (onChange) => {
      if (typeof window.matchMedia !== 'function') return () => {}
      const media = window.matchMedia(query)
      media.addEventListener('change', onChange)
      return () => media.removeEventListener('change', onChange)
    },
    () => typeof window.matchMedia === 'function' && window.matchMedia(query).matches,
    () => false,
  )
}

/** Below 768px the app uses bottom sheets instead of popovers and inline drawers. */
export const useIsMobile = (): boolean => useMediaQuery('(max-width: 767px)')

/** Below 640px views switch to their compact layouts (cards, readout bar, accordions). */
export const useIsCompact = (): boolean => useMediaQuery('(max-width: 639px)')
