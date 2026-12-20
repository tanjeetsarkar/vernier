export type MobilePane = 'sources' | 'research' | 'canvas' | 'board' | 'decisions'

const TABS: { id: MobilePane; label: string; icon: string }[] = [
  { id: 'sources', label: 'Sources', icon: '📁' },
  { id: 'research', label: 'Research', icon: '💬' },
  { id: 'canvas', label: 'Canvas', icon: '📊' },
  { id: 'board', label: 'Board', icon: '🧩' },
  { id: 'decisions', label: 'Decisions', icon: '✅' },
]

/** Phone-only bottom tab bar; badges flag pending approvals (Research) and unseen views (Canvas). */
export function MobileNav({
  active,
  badges,
  onSelect,
}: {
  active: MobilePane
  badges: Partial<Record<MobilePane, number>>
  onSelect: (pane: MobilePane) => void
}) {
  return (
    <nav
      aria-label="Sections"
      data-testid="mobile-nav"
      className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-5 border-t border-slate-200 bg-white pb-[env(safe-area-inset-bottom)] md:hidden"
    >
      {TABS.map((tab) => {
        const count = badges[tab.id] ?? 0
        return (
          <button
            key={tab.id}
            type="button"
            data-testid={`nav-${tab.id}`}
            aria-current={active === tab.id ? 'page' : undefined}
            className={`relative flex min-h-14 flex-col items-center justify-center gap-0.5 text-[11px] ${active === tab.id ? 'font-semibold text-sky-700' : 'text-slate-500'}`}
            onClick={() => onSelect(tab.id)}
          >
            <span aria-hidden className="text-lg leading-none">
              {tab.icon}
            </span>
            {tab.label}
            {count > 0 && (
              <span
                data-testid={`nav-badge-${tab.id}`}
                aria-label={`${count} new`}
                className="absolute top-1.5 left-1/2 ml-2 min-w-4 rounded-full bg-rose-600 px-1 text-[10px] leading-4 font-semibold text-white"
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
