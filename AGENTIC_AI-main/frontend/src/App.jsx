import { useCallback, useEffect, useState } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import Navbar from './components/common/Navbar'
import ProtectedRoute from './components/common/ProtectedRoute'
import { useAuth } from './context/AuthContext'
import { stripControlChars, validateSafeId } from './lib/security'
import { initialWorkflows } from './mock/mockData'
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
import WorkflowDetailPage from './pages/WorkflowDetailPage'

const STORAGE_KEY = 'agentic-workflows'
const ALLOWED_WORKFLOW_STATUSES = new Set(['COMPLETED', 'RUNNING', 'FAILED', 'AWAITING_APPROVAL', 'PENDING'])

function sanitizeWorkflowRecord(item) {
  if (!item || typeof item !== 'object') return null
  const safeId = validateSafeId(item.id)
  if (!safeId || typeof item.goal !== 'string') return null

  return {
    id: safeId,
    goal: stripControlChars(item.goal, { allowNewlines: true }).slice(0, 4000),
    status: ALLOWED_WORKFLOW_STATUSES.has(item.status) ? item.status : 'PENDING',
    tokens: Number.isFinite(Number(item.tokens)) ? Math.max(0, Number(item.tokens)) : 0,
    cost: Number.isFinite(Number(item.cost)) ? Math.max(0, Number(item.cost)) : 0,
    createdAt: typeof item.createdAt === 'string' ? item.createdAt : new Date().toISOString(),
    elapsed: Number.isFinite(Number(item.elapsed)) ? Math.max(0, Number(item.elapsed)) : 0,
    validationScore: Number.isFinite(Number(item.validationScore)) ? Math.min(100, Math.max(0, Number(item.validationScore))) : 0,
    feedback: typeof item.feedback === 'string' ? stripControlChars(item.feedback).slice(0, 1000) : '',
    logs: Array.isArray(item.logs) ? item.logs.slice(0, 200) : [],
    steps: Array.isArray(item.steps) ? item.steps.slice(0, 50) : [],
    isLiveRun: Boolean(item.isLiveRun),
  }
}

function loadWorkflows() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY))
    if (!Array.isArray(saved)) return initialWorkflows
    const sanitized = saved.map(sanitizeWorkflowRecord).filter(Boolean).slice(0, 50)
    return sanitized.length > 0 ? sanitized : initialWorkflows
  } catch {
    return initialWorkflows
  }
}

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
  const [workflows, setWorkflows] = useState(loadWorkflows)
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

  useEffect(() => {
    try {
      // Persist only non-live local preview workflows to avoid caching sensitive backend payloads
      const safeToCache = workflows.filter((w) => !w.isLiveRun).slice(0, 50)
      localStorage.setItem(STORAGE_KEY, JSON.stringify(safeToCache))
    } catch {
      // Storage unavailable fallback
    }
  }, [workflows])

  // Clear live backend workflows from memory on logout
  useEffect(() => {
    if (!isAuthenticated) {
      setWorkflows((current) => current.filter((w) => !w.isLiveRun))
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

        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </div>
  )
}
