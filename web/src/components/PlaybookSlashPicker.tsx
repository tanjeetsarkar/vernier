import { useEffect, useState } from 'react'

import { api } from '../api/client'
import type { SkillCommandSpec, SkillSpec } from '../api/skillTypes'

interface Props {
  projectId: string
  query: string
  onSelect: (insertText: string) => void
}

/** `/playbook` slash picker popover for active Playbooks and plugin slash commands. */
export function PlaybookSlashPicker({ projectId, query, onSelect }: Props) {
  const [items, setItems] = useState<{ id: string; label: string; desc: string; insert: string }[]>([])

  const active = query.startsWith('/') && !query.includes('\n') && query.length <= 40

  useEffect(() => {
    if (!active) return
    let live = true
    api.skillsCatalog(projectId).then(
      (cat) => {
        if (!live) return
        const cmds = cat.commands.map((c: SkillCommandSpec) => ({
          id: `cmd:${c.command_id}`,
          label: `/${c.name}`,
          desc: c.description,
          insert: `/${c.name} `,
        }))
        const skills = cat.active_skills.map((s: SkillSpec) => ({
          id: `sk:${s.skill_id}`,
          label: `/playbook:${s.name}`,
          desc: s.description,
          insert: `Use the "${s.name}" playbook: `,
        }))
        setItems([...cmds, ...skills])
      },
      () => {
        if (live) setItems([])
      },
    )
    return () => {
      live = false
    }
  }, [active, projectId])

  if (!active || items.length === 0) return null
  const needle = query.slice(1).toLowerCase()
  const filtered = items.filter(
    (it) =>
      !needle ||
      it.label.toLowerCase().includes(needle) ||
      it.desc.toLowerCase().includes(needle),
  )
  if (filtered.length === 0) return null

  return (
    <div
      role="listbox"
      aria-label="Playbooks"
      data-testid="playbook-slash-picker"
      className="absolute bottom-full left-0 z-30 mb-1 max-h-48 w-full max-w-md overflow-y-auto rounded-[var(--radius-control)] border border-border bg-surface p-1 text-xs shadow-lg"
    >
      <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wide text-ink-subtle">
        Playbooks &amp; Commands
      </div>
      {filtered.slice(0, 8).map((item) => (
        <button
          key={item.id}
          type="button"
          onClick={() => onSelect(item.insert)}
          className="flex w-full flex-col rounded px-2 py-1.5 text-left hover:bg-surface-subtle"
        >
          <span className="font-mono font-medium text-brand">{item.label}</span>
          <span className="truncate text-[11px] text-ink-muted">{item.desc}</span>
        </button>
      ))}
    </div>
  )
}
