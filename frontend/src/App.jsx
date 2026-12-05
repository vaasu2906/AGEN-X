import { useCallback, useEffect, useState } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import Navbar from './components/common/Navbar'
import ProtectedRoute from './components/common/ProtectedRoute'
import { useAuth } from './context/AuthContext'
import api, { transformRunToWorkflow } from './lib/api'
import { LoginPage, SignupPage } from './pages/AuthPages'
import AgentChatPage from './pages/AgentChatPage'
import AutomationsPage from './pages/AutomationsPage'
import DashboardPage from './pages/DashboardPage'
import DataPage from './pages/DataPage'
import HistoryPage from './pages/HistoryPage'
import McpPage from './pages/McpPage'
import RagPage from './pages/RagPage'
import RailwayPage from './pages/RailwayPage'
import SettingsPage from './pages/SettingsPage'
import SweAgentPage from './pages/SweAgentPage'
import ToolsPage from './pages/ToolsPage'
import UsersActivityPage from './pages/UsersActivityPage'
import WorkflowDetailPage from './pages/WorkflowDetailPage'

function ProtectedLayout({ children, theme, onToggleTheme }) {
  return (
    <>
      <Navbar theme={theme} onToggleTheme={onToggleTheme} />
      <main>{children}</main>
    </>
  )
}

export default function App() {
  const { isAuthenticated } = useAuth()
  const [workflows, setWorkflows] = useState([])
  const [theme, setTheme] = useState(() => {
    try {
      return localStorage.getItem('agentic-theme') === 'light' ? 'light' : 'dark'
    } catch {
      return 'dark'
    }
  })

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try {
      localStorage.setItem('agentic-theme', theme)
    } catch {
      // Storage unavailable fallback
    }
  }, [theme])

  // Load real backend workflow runs whenever authenticated, and clear on logout
  useEffect(() => {
    try {
      localStorage.removeItem('agentic-workflows')
    } catch {
      /* ignore */
    }
    if (!isAuthenticated) {
      setWorkflows([])
      return undefined
    }
    let mounted = true
    api
      .listRuns()
      .then((res) => {
        if (mounted && Array.isArray(res?.runs)) {
          setWorkflows(res.runs.map(transformRunToWorkflow))
        }
      })
      .catch(() => {
        /* keep current empty list if offline */
      })
    return () => {
      mounted = false
    }
  }, [isAuthenticated])

  const toggleTheme = useCallback(() => {
    setTheme((current) => (current === 'dark' ? 'light' : 'dark'))
  }, [])

  const createWorkflow = useCallback((workflow) => {
    setWorkflows((current) => [workflow, ...current.filter((w) => w.id !== workflow.id)])
  }, [])

  const updateWorkflow = useCallback((id, updater) => {
    setWorkflows((current) => {
      const exists = current.some((w) => w.id === id)
      if (!exists) {
        const item = typeof updater === 'function' ? updater(null) : updater
        return item ? [item, ...current] : current
      }
      return current.map((workflow) => {
        if (workflow.id !== id) return workflow
        return typeof updater === 'function' ? updater(workflow) : { ...workflow, ...updater }
      })
    })
  }, [])

  const syncBackendRuns = useCallback((backendWorkflows) => {
    setWorkflows((current) => {
      const map = new Map()
      for (const w of backendWorkflows) map.set(w.id, w)
      for (const w of current) if (!map.has(w.id)) map.set(w.id, w)
      return Array.from(map.values())
    })
  }, [])

  return (
    <div className="min-h-screen bg-canvas text-[#e8e8e1]">
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/signup" element={<SignupPage />} />

        {/* Standard authenticated user routes */}
        <Route element={<ProtectedRoute allowedRoles={['admin', 'operator', 'user']} />}>
          <Route
            path="/agent"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <AgentChatPage />
              </ProtectedLayout>
            }
          />
          <Route
            path="/rag"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <RagPage />
              </ProtectedLayout>
            }
          />
          <Route
            path="/railway"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <RailwayPage />
              </ProtectedLayout>
            }
          />
          <Route
            path="/"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <DashboardPage workflows={workflows} onCreateWorkflow={createWorkflow} />
              </ProtectedLayout>
            }
          />
          <Route
            path="/workflow/:id"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <WorkflowDetailPage workflows={workflows} updateWorkflow={updateWorkflow} />
              </ProtectedLayout>
            }
          />
          <Route
            path="/history"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <HistoryPage workflows={workflows} onSyncRuns={syncBackendRuns} />
              </ProtectedLayout>
            }
          />
        </Route>

        {/* Privileged operator/admin execution and data routes */}
        <Route element={<ProtectedRoute allowedRoles={['admin', 'operator']} />}>
          <Route
            path="/swe"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <SweAgentPage />
              </ProtectedLayout>
            }
          />
          <Route
            path="/automations"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <AutomationsPage />
              </ProtectedLayout>
            }
          />
          <Route
            path="/tools"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <ToolsPage />
              </ProtectedLayout>
            }
          />
          <Route
            path="/data"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <DataPage />
              </ProtectedLayout>
            }
          />
          <Route
            path="/settings"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <SettingsPage />
              </ProtectedLayout>
            }
          />
          <Route
            path="/mcp"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <McpPage />
              </ProtectedLayout>
            }
          />
        </Route>

        {/* Admin-only User Monitoring Panel */}
        <Route element={<ProtectedRoute allowedRoles={['admin']} />}>
          <Route
            path="/users"
            element={
              <ProtectedLayout theme={theme} onToggleTheme={toggleTheme}>
                <UsersActivityPage />
              </ProtectedLayout>
            }
          />
        </Route>

        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </div>
  )
}
