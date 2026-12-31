import type { Destination } from './WorkspaceBar'

export type MobilePane = Destination

const TABS: { id: MobilePane; label: string }[] = [
  { id: 'workspace', label: 'Workspace' },
  { id: 'data', label: 'Evidence' },
  { id: 'actions', label: 'Queue' },
]

function TabIcon({ id }: { id: MobilePane }) {
  if (id === 'workspace') {
    return (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
        <rect x="3" y="4" width="18" height="16" rx="2.5" />
        <line x1="9" y1="4" x2="9" y2="20" />
      </svg>
    )
  }
  if (id === 'data') {
    return (
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
        <ellipse cx="12" cy="5" rx="8" ry="3" />
        <path d="M4 5v14c0 1.66 3.58 3 8 3s8-1.34 8-3V5" />
        <path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3" />
      </svg>
    )
  }
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M9 11l3 3L22 4" />
      <path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" />
    </svg>
  )
}

/** Phone-only bottom navigation bar with strictly 3 tabs: Workspace, Data, Actions. */
export function MobileNav({
  active,
  badges,
  onSelect,
}: {
  active: MobilePane
  badges: Partial<Record<MobilePane, number>>
  onSelect: (pane: MobilePane) => void
}) {
  const activeIndex = Math.max(0, TABS.findIndex((t) => t.id === active))
  return (
    <nav
      aria-label="Sections"
      data-testid="mobile-nav"
      className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-3 border-t border-border bg-surface pb-[env(safe-area-inset-bottom)] md:hidden"
    >
      <span
        aria-hidden
        data-testid="mobile-nav-pill"
        className="v-nav-pill pointer-events-none absolute top-0 left-0 flex w-1/3 justify-center"
        style={{ transform: `translateX(${activeIndex * 100}%)` }}
      >
        <span className="h-0.5 w-8 rounded-full bg-brand" />
      </span>
      {TABS.map((tab) => {
        const count = badges[tab.id] ?? 0
        const isActive = active === tab.id
        return (
          <button
            key={tab.id}
            type="button"
            data-testid={`nav-${tab.id}`}
            aria-current={isActive ? 'page' : undefined}
            className={`relative flex min-h-14 flex-col items-center justify-center gap-1 text-[11px] transition-colors ${
              isActive ? 'font-semibold text-brand' : 'text-ink-muted'
            }`}
            onClick={() => onSelect(tab.id)}
          >
            <TabIcon id={tab.id} />
            <span>{tab.label}</span>
            {count > 0 && (
              <span
                data-testid={`nav-badge-${tab.id}`}
                aria-label={`${count} pending`}
                className="absolute top-1.5 left-1/2 ml-2 min-w-4 rounded-full bg-accent px-1 text-[10px] leading-4 font-semibold text-white"
              >
                {count}
              </span>
            )}
          </button>
        )
      })}
    </nav>
  )
}
