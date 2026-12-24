export function VernierLogo({ size = 24, showWordmark = true }: { size?: number; showWordmark?: boolean }) {
  return (
    <div className="inline-flex items-center gap-2.5 select-none">
      <svg
        width={size}
        height={size}
        viewBox="0 0 32 32"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-label="Vernier logo"
      >
        <rect x="2" y="2" width="28" height="28" rx="7" className="fill-surface stroke-border-strong" strokeWidth="1.5" />
        {/* Main ruler scale */}
        <line x1="7" y1="12" x2="25" y2="12" className="stroke-ink" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="9" y1="8" x2="9" y2="12" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="14" y1="9" x2="14" y2="12" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="19" y1="8" x2="19" y2="12" className="stroke-brand" strokeWidth="2" strokeLinecap="round" />
        <line x1="23" y1="9" x2="23" y2="12" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
        {/* Vernier sliding scale */}
        <line x1="7" y1="20" x2="25" y2="20" className="stroke-ink" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="12" y1="20" x2="12" y2="23" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="19" y1="16" x2="19" y2="24" className="stroke-accent" strokeWidth="2.2" strokeLinecap="round" />
        <line x1="24" y1="20" x2="24" y2="23" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
      </svg>
      {showWordmark && (
        <span className="font-semibold tracking-tight text-ink text-base">Vernier</span>
      )}
    </div>
  )
}
