import { useState } from 'react'

import type { AuthMe } from '../../api/types'
import type { Theme } from '../../lib/useTheme'
import { AdminPanel } from '../AdminPanel'
import { AdminLimitsSection } from './AdminLimitsSection'
import { AdminProvidersSection } from './AdminProvidersSection'
import { AdminSecuritySection } from './AdminSecuritySection'
import { AdminUsersSection } from './AdminUsersSection'
import { MyPreferencesSection } from './MyPreferencesSection'
import { ProjectSettingsSection } from './ProjectSettingsSection'

export type SettingsSectionId =
  | 'preferences'
  | 'project'
  | 'usage'
  | 'limits'
  | 'users'
  | 'providers'
  | 'security'

interface Props {
  principal: AuthMe | null
  projectId?: string
  theme: Theme
  onToggleTheme: () => void
  onSetTheme?: (next: Theme) => void
  initialSection?: SettingsSectionId
}

interface NavItem {
  id: SettingsSectionId
  label: string
  minRole: 'viewer' | 'analyst' | 'admin'
}

const ROLE_ORDER: Record<string, number> = { viewer: 0, analyst: 1, approver: 2, admin: 3 }

const NAV_ITEMS: NavItem[] = [
  { id: 'preferences', label: 'My Preferences', minRole: 'viewer' },
  { id: 'project', label: 'Project Settings', minRole: 'analyst' },
  { id: 'providers', label: 'Models & Providers', minRole: 'admin' },
  { id: 'limits', label: 'Limits & Budgets', minRole: 'admin' },
  { id: 'users', label: 'Users & Quotas', minRole: 'admin' },
  { id: 'security', label: 'Security, Playbooks & Audit', minRole: 'admin' },
  { id: 'usage', label: 'Usage & Audit Log', minRole: 'admin' },
]

/** Unified role-gated Settings workspace replacing scattered controls. */
export function SettingsWorkspace({
  principal,
  projectId,
  theme,
  onToggleTheme,
  onSetTheme,
  initialSection = 'preferences',
}: Props) {
  const rank = ROLE_ORDER[principal?.role ?? 'viewer'] ?? 0
  const isAdmin = rank >= ROLE_ORDER.admin
  const visibleItems = NAV_ITEMS.filter(
    (item) => rank >= ROLE_ORDER[item.minRole] && (item.id !== 'project' || Boolean(projectId)),
  )
  const validInitial = visibleItems.some((i) => i.id === initialSection) ? initialSection : 'preferences'
  const [section, setSection] = useState<SettingsSectionId>(validInitial)
  const activeSection = visibleItems.some((i) => i.id === section) ? section : 'preferences'

  return (
    <main
      className="flex min-h-0 flex-1 flex-col overflow-hidden bg-canvas md:flex-row"
      data-testid="settings-workspace"
    >
      <nav
        aria-label="Settings sections"
        className="flex shrink-0 gap-1 overflow-x-auto border-b border-border bg-surface p-2 md:w-60 md:flex-col md:border-r md:border-b-0 md:p-3"
      >
        <div className="mb-1 hidden px-2 text-[11px] font-semibold tracking-wide text-ink-subtle uppercase md:block">
          Settings
        </div>
        {visibleItems.map((item, idx) => {
          const active = activeSection === item.id
          const showAdminHeader = item.minRole === 'admin' && (idx === 0 || visibleItems[idx - 1].minRole !== 'admin')
          return (
            <div key={item.id} className="contents md:block">
              {showAdminHeader && (
                <div className="mt-3 mb-1 hidden px-2 text-[10px] font-semibold tracking-wide text-ink-subtle uppercase md:block">
                  Admin &amp; Governance
                </div>
              )}
              <button
                type="button"
                data-testid={`settings-nav-${item.id}`}
                onClick={() => setSection(item.id)}
                className={`w-full shrink-0 rounded-[var(--radius-control)] px-3 py-2 text-left text-xs font-medium transition-colors ${
                  active
                    ? 'bg-brand-soft text-brand'
                    : 'text-ink-muted hover:bg-surface-subtle hover:text-ink'
                }`}
              >
                {item.label}
              </button>
            </div>
          )
        })}
      </nav>

      <div className="min-h-0 flex-1 overflow-y-auto p-4 md:p-6">
        {activeSection === 'preferences' && (
          <MyPreferencesSection theme={theme} onToggleTheme={onToggleTheme} onSetTheme={onSetTheme} />
        )}
        {activeSection === 'project' && projectId && (
          <ProjectSettingsSection projectId={projectId} isAdmin={isAdmin} />
        )}
        {activeSection === 'usage' && isAdmin && (
          <div className="max-w-3xl space-y-4">
            <div>
              <h2 className="text-base font-semibold text-ink">Usage &amp; Audit Log</h2>
              <p className="mt-0.5 text-xs text-ink-muted">
                Organization token spend, latency, DLQ rate, and append-only governance audit trail.
              </p>
            </div>
            <AdminPanel />
          </div>
        )}
        {activeSection === 'limits' && isAdmin && <AdminLimitsSection />}
        {activeSection === 'users' && isAdmin && <AdminUsersSection />}
        {activeSection === 'providers' && isAdmin && <AdminProvidersSection />}
        {activeSection === 'security' && isAdmin && <AdminSecuritySection />}
      </div>
    </main>
  )
}
