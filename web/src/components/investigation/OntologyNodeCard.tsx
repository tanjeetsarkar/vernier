import { Handle, Position, type Node, type NodeProps } from '@xyflow/react'

export interface OntologyCardData extends Record<string, unknown> {
  label: string
  entityType: string
  mentionCount: number
  isFocal: boolean
  bloomDelayMs?: number
}

export type OntologyFlowNode = Node<OntologyCardData, 'ontology'>

function cardClasses(entityType: string, isFocal: boolean): string {
  const kind = entityType.toLowerCase()
  if (isFocal || kind === 'subject') {
    return 'border-brand bg-brand text-white shadow-md scale-105'
  }
  if (kind === 'competitor' || kind === 'organization') {
    return 'border-accent bg-accent-soft text-ink'
  }
  if (kind === 'strength') {
    return 'border-ok bg-ok-soft text-ink'
  }
  if (kind === 'risk') {
    return 'border-danger bg-danger-soft text-ink'
  }
  if (kind === 'metric' || kind === 'person') {
    return 'border-brand bg-brand-soft text-ink'
  }
  return 'border-border-strong bg-surface text-ink'
}

/** Compact 2-line typed ontology node card matching Vernier v1.1 Tailwind v4 tokens. */
export function OntologyNodeCard({ data, selected }: NodeProps<OntologyFlowNode>) {
  const focal = data.isFocal || data.entityType.toLowerCase() === 'subject'
  return (
    <div
      data-testid="ontology-node-card"
      data-entity-type={data.entityType}
      style={{ animationDelay: data.bloomDelayMs ? `${data.bloomDelayMs}ms` : undefined }}
      className={`v-node-bloom max-w-[180px] min-w-[120px] rounded-[var(--radius-card)] border px-3 py-2 text-left transition-shadow ${cardClasses(
        data.entityType,
        focal,
      )} ${selected ? 'ring-2 ring-brand/60' : ''}`}
    >
      <Handle type="target" position={Position.Top} className="!h-1.5 !w-1.5 !opacity-0" />
      <Handle type="target" position={Position.Left} id="l" className="!h-1.5 !w-1.5 !opacity-0" />
      <div className="flex items-center justify-between gap-2">
        <span
          className={`truncate font-mono text-[10px] font-semibold tracking-wide uppercase ${
            focal ? 'text-white/85' : 'text-ink-muted'
          }`}
        >
          {data.entityType}
        </span>
        <span
          className={`inline-flex h-4 min-w-4 shrink-0 items-center justify-center rounded-full px-1 font-mono text-[10px] ${
            focal ? 'bg-white/20 text-white' : 'bg-surface/80 text-ink-muted'
          }`}
          title={`${data.mentionCount} mention(s)`}
        >
          {data.mentionCount}
        </span>
      </div>
      <div className="mt-0.5 line-clamp-2 text-xs leading-tight font-semibold break-words">
        {data.label}
      </div>
      <Handle type="source" position={Position.Bottom} className="!h-1.5 !w-1.5 !opacity-0" />
      <Handle type="source" position={Position.Right} id="r" className="!h-1.5 !w-1.5 !opacity-0" />
    </div>
  )
}
