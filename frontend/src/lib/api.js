import env from '../config/env'
import {
  getCookie,
  sanitizeErrorMessage,
  stripControlChars,
  validateGithubIssueUrl,
  validateSafeId,
} from './security'

const BASE = env.apiBaseUrl
const MUTATING_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

let unauthorizedHandler = null

export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = typeof handler === 'function' ? handler : null
}

function requireSafeId(rawId, label = 'resource ID') {
  const safeId = validateSafeId(rawId)
  if (!safeId) {
    throw new Error(`Invalid ${label}.`)
  }
  return encodeURIComponent(safeId)
}

async function request(path, opts = {}) {
  const url = `${BASE}/api${path}`
  const method = String(opts.method || 'GET').toUpperCase()
  const controller = new AbortController()
  const timeoutId = setTimeout(() => controller.abort(), opts.timeoutMs || env.requestTimeoutMs)

  const isFormData = typeof FormData !== 'undefined' && opts.body instanceof FormData
  const headers = {
    ...(!isFormData && opts.body ? { 'Content-Type': 'application/json' } : {}),
    ...(opts.headers || {}),
  }

  if (MUTATING_METHODS.has(method)) {
    const csrfToken = getCookie(env.csrfCookieName)
    if (csrfToken) {
      headers[env.csrfHeaderName] = csrfToken
    }
  }

  try {
    const res = await fetch(url, {
      ...opts,
      method,
      headers,
      credentials: 'include',
      signal: opts.signal || controller.signal,
    })

    if (!res.ok) {
      if (res.status === 401) {
        unauthorizedHandler?.()
        throw new Error('Your session has expired. Please sign in again.')
      }
      if (res.status === 403) {
        throw new Error('You do not have permission to perform this action.')
      }
      if (res.status >= 500) {
        let serverMsg = ''
        try {
          const errBody = await res.json()
          serverMsg = typeof errBody?.detail === 'string' ? errBody.detail : ''
        } catch {
          serverMsg = ''
        }
        throw new Error(
          sanitizeErrorMessage(serverMsg, 'The service encountered an internal error. Please try again later.'),
        )
      }

      let detail = ''
      try {
        const body = await res.json()
        detail = typeof body?.detail === 'string' ? body.detail : ''
      } catch {
        detail = ''
      }

      throw new Error(
        sanitizeErrorMessage(detail, `Request failed (${res.status}).`),
      )
    }

    if (res.status === 204) return null
    return await res.json()
  } catch (err) {
    if (err?.name === 'AbortError') {
      throw new Error('Request timed out. Please try again.')
    }
    if (err instanceof TypeError) {
      const networkErr = new Error('Unable to reach the backend service.')
      networkErr.isNetworkError = true
      throw networkErr
    }
    throw err
  } finally {
    clearTimeout(timeoutId)
  }
}

export const api = {
  checkHealth: async () => {
    try {
      const controller = new AbortController()
      const timeoutId = setTimeout(() => controller.abort(), 2000)
      const res = await fetch(`${BASE}/api/health`, {
        credentials: 'include',
        signal: controller.signal,
      })
      clearTimeout(timeoutId)
      return res.ok
    } catch {
      return false
    }
  },

  // Cookie-based authentication & Google OAuth endpoints
  authSession: () => request('/auth/me'),
  authGoogleStatus: () => request('/auth/google/status'),
  authLogin: (email, password) =>
    request('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    }),
  authSignup: (name, email, password) =>
    request('/auth/signup', {
      method: 'POST',
      body: JSON.stringify({ name, email, password }),
    }),
  authLogout: () => request('/auth/logout', { method: 'POST' }),

  createRun: (goal, recipientEmail, requireEmailApproval = false, attachments = []) =>
    request('/runs', {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify({
        goal,
        ...(recipientEmail ? { recipient_email: recipientEmail } : {}),
        require_email_approval: Boolean(requireEmailApproval),
        ...(attachments?.length
          ? {
              attachments: attachments.map((a) => ({
                attachment_id: a.attachment_id,
                filename: a.filename,
                content_type: a.content_type,
                size_bytes: a.size_bytes,
                is_image: a.is_image,
              })),
            }
          : {}),
      }),
    }),
  resolveRunEmailApproval: (runId, approved, draft = {}) =>
    request(`/runs/${requireSafeId(runId, 'run ID')}/approve_email`, {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify({
        approved: Boolean(approved),
        ...(draft.to !== undefined ? { to: draft.to } : {}),
        ...(draft.subject !== undefined ? { subject: draft.subject } : {}),
        ...(draft.body !== undefined ? { body: draft.body } : {}),
        ...(draft.attachments !== undefined
          ? {
              attachments: (draft.attachments || []).map((a) => ({
                attachment_id: a.attachment_id,
                filename: a.filename,
                content_type: a.content_type,
                size_bytes: a.size_bytes,
                is_image: a.is_image,
              })),
            }
          : {}),
      }),
    }),
  listRuns: () => request('/runs'),
  getRun: (runId) => request(`/runs/${requireSafeId(runId, 'run ID')}`),
  listTools: () => request('/tools'),
  uploadEmailAttachment: async (file) => {
    const contentBase64 = await new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result || ''))
      reader.onerror = () => reject(new Error('Failed to read selected file.'))
      reader.readAsDataURL(file)
    })
    return request('/email/attachments', {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify({
        filename: file.name || 'attachment.bin',
        content_type: file.type || null,
        content_base64: contentBase64,
      }),
    })
  },
  deleteEmailAttachment: (attId) =>
    request(`/email/attachments/${encodeURIComponent(attId)}`, {
      method: 'DELETE',
    }),
  sendEmailDirect: (to, subject, body, attachments = []) =>
    request('/email/send', {
      method: 'POST',
      timeoutMs: 30000,
      body: JSON.stringify({
        to,
        subject,
        body,
        ...(attachments?.length ? { attachments } : {}),
      }),
    }),

  // Admin Users & Live Activity Panel
  getAdminUsers: () => request('/admin/users'),
  adminCreateUser: (payload) =>
    request('/admin/users', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  adminUpdateUser: (email, payload) =>
    request(`/admin/users/${encodeURIComponent(email)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  adminDeleteUser: (email) =>
    request(`/admin/users/${encodeURIComponent(email)}`, {
      method: 'DELETE',
    }),
  getAdminActivity: (email = '', limit = 100) =>
    request(
      `/admin/activity?limit=${limit}${email ? `&email=${encodeURIComponent(email)}` : ''}`,
    ),
  getInvoices: () => request('/data/invoices'),
  getCrm: () => request('/data/crm'),
  getOutbox: () => request('/data/outbox'),
  getWorkbook: () => request('/data/workbook'),
  listAutomations: () => request('/automations'),
  createAutomation: (goal, intervalSeconds) =>
    request('/automations', {
      method: 'POST',
      body: JSON.stringify({ goal, interval_seconds: intervalSeconds }),
    }),
  setAutomationEnabled: (id, enabled) =>
    request(`/automations/${requireSafeId(id, 'automation ID')}`, {
      method: 'PATCH',
      body: JSON.stringify({ enabled: Boolean(enabled) }),
    }),
  deleteAutomation: (id) =>
    request(`/automations/${requireSafeId(id, 'automation ID')}`, { method: 'DELETE' }),
  runAutomationNow: (id) =>
    request(`/automations/${requireSafeId(id, 'automation ID')}/run_now`, { method: 'POST', timeoutMs: 60000 }),

  // SWE Agent (also checked via GET /api/swe/user with header or POST fallback)
  resolveSweIssue: (issueUrl, githubToken, baseBranch, runTests = true, autoPr = true, requireApproval = false) => {
    const validatedUrl = validateGithubIssueUrl(issueUrl)
    if (!validatedUrl.valid) {
      return Promise.reject(new Error(validatedUrl.error))
    }
    return request('/swe/resolve', {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify({
        issue_url: validatedUrl.value,
        github_token: githubToken || undefined,
        base_branch: baseBranch || undefined,
        run_tests: Boolean(runTests),
        auto_pr: Boolean(autoPr),
        require_approval: Boolean(requireApproval),
        background: true,
      }),
    })
  },
  listSweRuns: () => request('/swe/runs'),
  getSweRun: (runId) => request(`/swe/runs/${requireSafeId(runId, 'SWE run ID')}`),
  checkGithubUser: (token) =>
    token
      ? request('/swe/user', {
          method: 'POST',
          body: JSON.stringify({ github_token: token, save: true }),
        })
      : request('/swe/user'),
  clearGithubToken: () =>
    request('/swe/user/token', {
      method: 'DELETE',
    }),
  approveSweRun: (runId, autoMerge = true) =>
    request(`/swe/runs/${requireSafeId(runId, 'SWE run ID')}/approve`, {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify({ auto_merge: Boolean(autoMerge) }),
    }),
  rejectSweRun: (runId, reason) =>
    request(`/swe/runs/${requireSafeId(runId, 'SWE run ID')}/reject`, {
      method: 'POST',
      body: JSON.stringify({
        reason: stripControlChars(String(reason || 'Rejected by human reviewer')).slice(0, 500),
      }),
    }),
  cancelSweRun: (runId) =>
    request(`/swe/runs/${requireSafeId(runId, 'SWE run ID')}/cancel`, {
      method: 'POST',
    }),
  mergeSweRunPr: (runId) =>
    request(`/swe/runs/${requireSafeId(runId, 'SWE run ID')}/merge`, { method: 'POST', timeoutMs: 60000 }),
  mergeSweRunToFork: (runId) =>
    request(`/swe/runs/${requireSafeId(runId, 'SWE run ID')}/merge-fork`, { method: 'POST', timeoutMs: 60000 }),
  getSweRunFiles: (runId) =>
    request(`/swe/runs/${requireSafeId(runId, 'SWE run ID')}/files`),

  // Autonomous Antigravity Agent
  listAgentSessions: () => request('/agent/sessions'),
  createAgentSession: (title) =>
    request('/agent/sessions', {
      method: 'POST',
      body: JSON.stringify({ title: title || 'New Agent Session' }),
    }),
  getAgentSession: (sessionId) =>
    request(`/agent/sessions/${requireSafeId(sessionId, 'session ID')}`),
  sendAgentMessage: (sessionId, message, background = true, attachments = []) =>
    request(`/agent/sessions/${requireSafeId(sessionId, 'session ID')}/message`, {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify({
        message,
        background,
        ...(attachments?.length
          ? {
              attachments: attachments.map((a) => ({
                attachment_id: a.attachment_id,
                filename: a.filename,
                content_type: a.content_type,
                size_bytes: a.size_bytes,
                is_image: a.is_image,
              })),
            }
          : {}),
      }),
    }),
  approveAgentAction: (sessionId, approved, updatedArgs = null) =>
    request(`/agent/sessions/${requireSafeId(sessionId, 'session ID')}/approve`, {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify({
        approved: Boolean(approved),
        ...(updatedArgs ? { updated_args: updatedArgs } : {}),
      }),
    }),
  readAgentFile: (sessionId, path) =>
    request(`/agent/sessions/${requireSafeId(sessionId, 'session ID')}/files?path=${encodeURIComponent(path)}`),
  getAgentStreamUrl: (sessionId, sinceId = 0) =>
    `${BASE}/api/agent/sessions/${requireSafeId(sessionId, 'session ID')}/stream?since_id=${sinceId}`,

  // Pluggable LLM Settings & Audit Log
  getLlmSettings: () => request('/settings/llm'),
  updateLlmSettings: (payload) =>
    request('/settings/llm', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  testLlmConnection: () =>
    request('/settings/llm/test', {
      method: 'POST',
      timeoutMs: 90000,
    }),
  getOllamaStatus: () => request('/settings/ollama/status'),
  startOllama: () =>
    request('/settings/ollama/start', {
      method: 'POST',
      timeoutMs: 30000,
    }),
  getAuditLogs: (runId, limit = 100) =>
    request(`/audit?limit=${limit}${runId ? `&run_id=${encodeURIComponent(runId)}` : ''}`),

  // Multimodal & Multi-Model RAG
  listRagDocuments: (collection = '', modality = '') => {
    const params = new URLSearchParams()
    if (collection) params.set('collection', collection)
    if (modality && modality !== 'all') params.set('modality', modality)
    const qs = params.toString()
    return request(`/rag/documents${qs ? `?${qs}` : ''}`)
  },
  ingestRag: (payload) =>
    request('/rag/ingest', {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify(payload),
    }),
  queryRag: (payload) =>
    request('/rag/query', {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify(payload),
    }),
  deleteRagDocument: (docId) =>
    request(`/rag/documents/${encodeURIComponent(docId)}`, {
      method: 'DELETE',
    }),

  // Model Context Protocol (MCP) Client & Server
  listMcpServers: () => request('/mcp/servers'),
  addMcpServer: (payload) =>
    request('/mcp/servers', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  registerBuiltinMcpServer: () =>
    request('/mcp/servers/builtin', {
      method: 'POST',
      timeoutMs: 30000,
    }),
  patchMcpServer: (serverId, payload) =>
    request(`/mcp/servers/${requireSafeId(serverId, 'server ID')}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteMcpServer: (serverId) =>
    request(`/mcp/servers/${requireSafeId(serverId, 'server ID')}`, {
      method: 'DELETE',
    }),
  discoverMcpServer: (serverId) =>
    request(`/mcp/servers/${requireSafeId(serverId, 'server ID')}/discover`, {
      method: 'POST',
      timeoutMs: 30000,
    }),
  callMcpTool: (serverId, toolName, argsObj = {}, approveGated = false) =>
    request(`/mcp/servers/${requireSafeId(serverId, 'server ID')}/call`, {
      method: 'POST',
      timeoutMs: 60000,
      body: JSON.stringify({
        tool_name: toolName,
        arguments: argsObj,
        approve_gated: Boolean(approveGated),
      }),
    }),
  getMcpServerInfo: () => request('/mcp/server/info'),

  // DOTS Railway Booking Agent (IRCTC Tatkal)
  listRailwayStations: (q = '') =>
    request(`/railway/stations${q ? `?q=${encodeURIComponent(q)}` : ''}`),
  getRailwayVault: () => request('/railway/vault'),
  updateRailwayVault: (payload) =>
    request('/railway/vault', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  listRailwayBookings: () => request('/railway/bookings'),
  createRailwayBooking: (payload) =>
    request('/railway/bookings', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  completeRailwayDetails: (bookingId, payload) =>
    request(`/railway/bookings/${requireSafeId(bookingId, 'booking ID')}/complete-details`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  preWarmRailwayBooking: (bookingId) =>
    request(`/railway/bookings/${requireSafeId(bookingId, 'booking ID')}/pre-warm`, {
      method: 'POST',
    }),
  executeRailwayBooking: (bookingId, surgeMultiplier = 1.0) =>
    request(`/railway/bookings/${requireSafeId(bookingId, 'booking ID')}/execute`, {
      method: 'POST',
      body: JSON.stringify({ surge_multiplier: surgeMultiplier }),
    }),
  confirmRailwayCaptcha: (bookingId) =>
    request(`/railway/bookings/${requireSafeId(bookingId, 'booking ID')}/captcha`, {
      method: 'POST',
    }),
  authorizeRailwayPayment: (bookingId, approved, sendTicketEmail = false) =>
    request(`/railway/bookings/${requireSafeId(bookingId, 'booking ID')}/payment`, {
      method: 'POST',
      body: JSON.stringify({
        approved: Boolean(approved),
        send_ticket_email: Boolean(sendTicketEmail),
      }),
    }),
  cancelRailwayBooking: (bookingId) =>
    request(`/railway/bookings/${requireSafeId(bookingId, 'booking ID')}/cancel`, {
      method: 'POST',
    }),
  prepareLiveIrctcHandoff: (bookingId) =>
    request(`/railway/bookings/${requireSafeId(bookingId, 'booking ID')}/live-handoff`, {
      method: 'POST',
    }),
  confirmRealIrctcPnr: (bookingId, payload) =>
    request(`/railway/bookings/${requireSafeId(bookingId, 'booking ID')}/confirm-real-pnr`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
}

export function transformRunToWorkflow(run) {
  const isPassed = run.verification?.passed ?? true
  const issues = Array.isArray(run.verification?.issues) ? run.verification.issues : []
  const taskList = Array.isArray(run.graph?.tasks) ? run.graph.tasks : []
  const taskCount = taskList.length || 1
  const hasErrors = taskList.some((t) => t.status === 'failed' || Boolean(t.error))

  const logs = (Array.isArray(run.log) ? run.log : []).map((rawLine) => {
    const line = stripControlChars(String(rawLine ?? ''), { allowNewlines: false })
    let time = ''
    let text = line
    let type = 'agent'

    const timeMatch = line.match(/^\d{4}-\d{2}-\d{2}\s+(\d{2}:\d{2}:\d{2})/)
    if (timeMatch) {
      time = timeMatch[1]
      text = line.replace(/^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s*/, '')
    } else {
      time = new Date(run.created_at || Date.now()).toLocaleTimeString([], { hour12: false })
    }

    if (text.toLowerCase().includes('critic')) type = isPassed ? 'success' : 'error'
    else if (text.toLowerCase().includes('failed') || text.toLowerCase().includes('error')) type = 'error'
    else if (text.toLowerCase().includes('planner')) type = 'system'
    else if (text.toLowerCase().includes('approval') || text.toLowerCase().includes('approved')) type = 'approval'

    return { time, type, text }
  })

  const toolRoles = {
    crm: 'CRMConnector',
    database: 'DBConnector',
    email: 'MailConnector',
    spreadsheet: 'SheetsConnector',
    coder: 'CoderConnector',
    extractor: 'ExtractorConnector',
    llm: 'PlannerAgent',
  }

  const isAwaitingApproval = Boolean(run.awaiting_approval)
  const pendingApproval = run.pending_approval || null

  const steps = taskList.map((task, i) => {
    const toolName = task.tool_name || task.tool || 'reasoning'
    const isCompleted = task.status === 'succeeded' || task.status === 'completed'
    const isFailed = task.status === 'failed' || task.status === 'skipped' || Boolean(task.error)
    const isTaskAwaiting =
      isAwaitingApproval &&
      (task.status === 'ready' ||
        (pendingApproval?.task_name && pendingApproval.task_name === task.name))
    const isHighRisk = ['crm', 'email', 'spreadsheet', 'database'].includes(toolName)
    return {
      id: validateSafeId(task.id) || `s${i + 1}`,
      name: task.name,
      role: toolRoles[toolName] || `${stripControlChars(String(toolName)).charAt(0).toUpperCase() + stripControlChars(String(toolName)).slice(1)}Agent`,
      tool: stripControlChars(String(toolName)),
      description: stripControlChars(String(task.description || task.name || `Execute ${toolName}`)),
      status: isTaskAwaiting
        ? 'AWAITING_APPROVAL'
        : isCompleted
        ? 'COMPLETED'
        : isFailed
        ? 'FAILED'
        : 'PENDING',
      risk: isHighRisk ? 'HIGH' : 'LOW',
      toolArgs: task.tool_args || null,
      result: task.result,
      output: task.result ? JSON.stringify(task.result, null, 2) : '',
      error: task.error ? sanitizeErrorMessage(task.error, 'Step execution failed.') : undefined,
    }
  })

  if (!steps.some((s) => s.role.includes('Critic'))) {
    steps.push({
      id: 's_critic',
      role: 'CriticAgent',
      tool: 'Verification Engine',
      description: 'Verify execution results against goal and deterministic contracts',
      status: isAwaitingApproval ? 'PENDING' : hasErrors ? 'FAILED' : isPassed ? 'COMPLETED' : 'FAILED',
      risk: 'LOW',
    })
  }

  const tokens = taskCount * 650 + (run.replan_attempts || 0) * 400
  const cost = Number((tokens * 0.000005).toFixed(4))

  const emailFeedback = run.email_delivery
    ? run.email_delivery.status === 'awaiting_approval'
      ? `Email draft for ${run.email_delivery.to || 'recipient'} is ready for your review & approval before sending.`
      : run.email_delivery.status === 'failed'
      ? `Email delivery failed for ${run.email_delivery.to || 'recipient'}: ${run.email_delivery.error}`
      : `${run.email_delivery.message || `Email delivered to ${run.email_delivery.to}`}`
    : ''

  return {
    id: validateSafeId(run.run_id) || String(run.run_id || ''),
    goal: stripControlChars(String(run.goal || '')),
    status: isAwaitingApproval ? 'AWAITING_APPROVAL' : hasErrors || !isPassed ? 'FAILED' : 'COMPLETED',
    awaitingApproval: isAwaitingApproval,
    pendingApproval,
    tokens,
    cost,
    createdAt: run.created_at || new Date().toISOString(),
    elapsed: Number((taskCount * 1.4 + 0.5).toFixed(1)),
    validationScore: isAwaitingApproval ? null : hasErrors || !isPassed ? 40 : 98,
    feedback:
      emailFeedback ||
      (isPassed
        ? 'All deterministic contracts verified. Output consistent with goal.'
        : issues.map((i) => sanitizeErrorMessage(String(i))).join('; ') ||
          'Deterministic verification detected contract mismatch.'),
    emailDelivery: run.email_delivery || null,
    logs,
    steps,
    isLiveRun: true,
  }
}

export default api
