import { useEffect, useRef, useState, type FormEvent } from 'react'

import { api, followTransform } from '../../api/client'
import type { BoardEntity, TransformJob } from '../../api/investigationTypes'
import type { PluginInfo } from '../../api/types'

interface Parameter {
  title?: string
  type?: string
  anyOf?: { type?: string }[]
  description?: string
  enum?: string[]
  default?: unknown
}

function parameterType(param: Parameter): string {
  return param.type ?? param.anyOf?.find((option) => option.type !== 'null')?.type ?? 'string'
}

export function TransformPanel({ entity, projectId, plugins, webEnabled, onChange }: {
  entity: BoardEntity
  projectId: string
  plugins: PluginInfo[]
  webEnabled: boolean
  onChange: () => void
}) {
  const choices = plugins.filter((plugin) => plugin.category === 'transform' && plugin.input_schemas.includes(entity.schema_type))
  const [name, setName] = useState('')
  const [job, setJob] = useState<TransformJob | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [recommendation, setRecommendation] = useState<{ names: string[]; error?: string }>({ names: [] })
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    let live = true
    void api.recommendedTransforms(projectId, entity.id).then(
      (items) => { if (live) setRecommendation({ names: items.map((item) => item.name) }) },
      (e: unknown) => { if (live) setRecommendation({ names: [], error: String(e) }) },
    )
    return () => { live = false }
  }, [entity.id, projectId, webEnabled, job?.status])
  const rank = new Map(recommendation.names.map((key, index) => [key, index]))
  const recommended = choices.filter((item) => rank.has(item.name))
    .sort((a, b) => (rank.get(a.name) ?? 0) - (rank.get(b.name) ?? 0))
  const other = choices.filter((item) => !rank.has(item.name))
  const choice = choices.find((plugin) => plugin.name === name)
  let unavailable = choice?.unavailable_reason
  if (!unavailable && choice?.uses_web && !webEnabled) unavailable = 'Enable Allow public web search in the workspace header first.'
  const parameters = (choice?.input_schema.properties ?? {}) as Record<string, Parameter>
  const required = (choice?.input_schema.required ?? []) as string[]

  const run = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!choice || unavailable || busy) return
    const form = new FormData(event.currentTarget)
    const values: Record<string, string | number | boolean> = {}
    for (const [property, parameter] of Object.entries(parameters)) {
      const value = form.get(property)
      if (parameterType(parameter) === 'boolean') values[property] = value === 'on'
      else if (typeof value === 'string' && value.trim()) {
        values[property] = ['number', 'integer'].includes(parameterType(parameter)) ? Number(value) : value.trim()
      }
    }
    const controller = new AbortController()
    request.current = controller
    setError('')
    setBusy(true)
    setJob(null)
    try {
      const queued = await api.startTransform(projectId, entity.id, choice.name, values)
      if (controller.signal.aborted) return
      setJob(queued)
      const finished = await followTransform(projectId, queued.id, controller.signal, setJob)
      if (controller.signal.aborted) return
      setJob(finished)
      if (finished.status === 'completed') onChange()
    } catch (e) {
      if (!controller.signal.aborted) setError(String(e))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  if (!choices.length) return <p className="text-sm text-slate-500">No transforms for {entity.schema_type} nodes.</p>
  return (
    <form onSubmit={(event) => void run(event)} className="space-y-2" aria-label="Transform">
      <label className="block text-sm font-semibold">
        Choose transform
        <select value={name} disabled={busy} onChange={(event) => { setName(event.target.value); setJob(null); setError('') }}
          className="mt-1 w-full rounded border border-slate-300 bg-white p-2 font-normal">
          <option value="">Select a transform</option>
          {recommended.length > 0 && <optgroup label="Recommended">
            {recommended.map((plugin) => <option key={plugin.name} value={plugin.name}>{plugin.name}</option>)}
          </optgroup>}
          {other.length > 0 && <optgroup label="All other matching transforms">
            {other.map((plugin) => <option key={plugin.name} value={plugin.name}>{plugin.name}</option>)}
          </optgroup>}
        </select>
      </label>
      {recommendation.error && <p role="status" className="text-xs text-amber-800">Could not load recommendations: {recommendation.error}</p>}
      {choice && <p className="text-xs text-slate-600">{choice.description}</p>}
      {unavailable && <p className="text-xs text-amber-800">{unavailable}</p>}
      {choice && !unavailable && (
        <fieldset key={choice.name} className="space-y-2" disabled={busy}>
          {Object.entries(parameters).map(([field, param]) => {
            const label = param.title ?? field
            const control = 'w-full rounded border border-slate-300 bg-white px-2 py-1.5'
            const kind = parameterType(param)
            if (kind === 'boolean') return (
              <label key={field} className="flex gap-2 text-sm">
                <input name={field} type="checkbox" defaultChecked={param.default === true} />
                {label}
              </label>
            )
            const def = typeof param.default === 'string' || typeof param.default === 'number' ? param.default : ''
            return (
              <label key={field} className="block text-sm">
                {label}
                {param.enum ? (
                  <select className={control} name={field} defaultValue={def} required={required.includes(field)}>
                    {param.enum.map((value) => <option key={value} value={value}>{value}</option>)}
                  </select>
                ) : (
                  <input className={control} name={field} defaultValue={def} required={required.includes(field)}
                    type={['integer', 'number'].includes(kind) ? 'number' : 'text'} />
                )}
                {param.description && <span className="text-xs text-slate-500">{param.description}</span>}
              </label>
            )
          })}
          <button type="submit" className="rounded bg-sky-700 px-3 py-2 text-sm text-white disabled:opacity-50">
            Run transform
          </button>
        </fieldset>
      )}
      {job && (
        <div role="status" data-testid="transform-job-status" className="rounded bg-slate-100 p-2 text-sm">
          <p>Transform {job.status}{job.status === 'completed' ? ` · ${job.result_count} evidence item${job.result_count === 1 ? '' : 's'}` : ''}</p>
          {job.error && <p className="text-rose-700">{job.error}</p>}
          {job.result?.ui_messages.map((message, index) => <p key={index}>{message.text}</p>)}
        </div>
      )}
      {error && <p role="alert" className="text-sm text-rose-700">{error}</p>}
    </form>
  )
}
