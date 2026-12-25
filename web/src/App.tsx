import { useCallback, useEffect, useRef, useState } from 'react'

import { api } from './api/client'
import type { WorkspaceStatus } from './api/types'
import { ProjectWorkbench } from './components/ProjectWorkbench'
import { WorkspaceBar, type Destination } from './components/WorkspaceBar'
import { useSheet } from './lib/sheet'
import { useIsMobile } from './lib/useMediaQuery'
import { useProjects } from './lib/useProjects'
import { useTheme } from './lib/useTheme'

export default function App() {
  const [status, setStatus] = useState<WorkspaceStatus | null>(null)
  const [workspaceError, setWorkspaceError] = useState<string | null>(null)
  const [webBusy, setWebBusy] = useState(false)
  const [keyRevision, setKeyRevision] = useState(0)
  const [destination, setDestination] = useState<Destination>('workspace')
  const [pendingByProject, setPendingByProject] = useState<Record<string, number>>({})
  const [learningRequest, setLearningRequest] = useState<{ projectId: string } | null>(null)
  const [boardRequest, setBoardRequest] = useState<{ projectId: string; seq: number } | null>(null)
  const [extensionsRequest, setExtensionsRequest] = useState<{ projectId: string; seq: number } | null>(null)
  const workspaceRequest = useRef(0)
  const projects = useProjects()
  const mobile = useIsMobile()
  const { close } = useSheet()
  const { theme, toggleTheme } = useTheme()

  const loadWorkspace = useCallback((work: () => Promise<WorkspaceStatus>) => {
    const version = ++workspaceRequest.current
    return work().then(
      (result) => {
        if (version !== workspaceRequest.current) return
        setStatus(result)
        setWorkspaceError(null)
      },
      (e: unknown) => {
        if (version === workspaceRequest.current) setWorkspaceError(String(e))
      },
    )
  }, [])

  useEffect(() => {
    void loadWorkspace(api.workspace)
  }, [loadWorkspace])
  useEffect(close, [close, projects.id])

  const onPendingApprovals = useCallback((projectId: string, count: number) => {
    setPendingByProject((prev) => (prev[projectId] === count ? prev : { ...prev, [projectId]: count }))
  }, [])

  return (
    <div className="flex h-full flex-col bg-canvas text-ink">
      <WorkspaceBar
        status={status}
        error={workspaceError}
        webBusy={webBusy}
        onToggleWeb={(enabled) => {
          setWebBusy(true)
          void loadWorkspace(() => api.setWebSearch(enabled)).finally(() => setWebBusy(false))
        }}
        onKeySaved={() => {
          void loadWorkspace(api.workspace)
          void projects.refresh()
          setKeyRevision((n) => n + 1)
        }}
        projects={projects.projects}
        projectId={projects.id}
        creatingProject={projects.creating}
        savingProject={projects.saving}
        projectError={projects.error}
        onSelectProject={projects.select}
        onCreateProject={projects.create}
        onPatchProject={projects.patch}
        onOpenLearning={() => setLearningRequest({ projectId: projects.id })}
        onOpenExtensions={() =>
          setExtensionsRequest((prev) => ({ projectId: projects.id, seq: (prev?.seq ?? 0) + 1 }))
        }
        onOpenBoard={() => {
          setDestination('workspace')
          setBoardRequest((prev) => ({ projectId: projects.id, seq: (prev?.seq ?? 0) + 1 }))
        }}
        destination={destination}
        onNavigate={setDestination}
        pendingApprovals={pendingByProject[projects.id] ?? 0}
        theme={theme}
        onToggleTheme={toggleTheme}
      />
      {projects.visited.map((id) => (
        <ProjectWorkbench
          key={id}
          projectId={id}
          active={id === projects.id}
          mobile={mobile}
          destination={destination}
          onNavigate={setDestination}
          onPendingApprovals={onPendingApprovals}
          keyRevision={keyRevision}
          webEnabled={status?.settings.web_search_enabled ?? false}
          onProjectsChanged={projects.refresh}
          learningRequest={learningRequest?.projectId === id ? learningRequest : null}
          boardRequest={boardRequest?.projectId === id ? boardRequest : null}
          extensionsRequest={extensionsRequest?.projectId === id ? extensionsRequest : null}
          onOpenExtensions={() =>
            setExtensionsRequest((prev) => ({ projectId: projects.id, seq: (prev?.seq ?? 0) + 1 }))
          }
        />
      ))}
    </div>
  )
}
