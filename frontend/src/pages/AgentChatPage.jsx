import { useEffect, useRef, useState } from 'react'
import {
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
  FileCode,
  FolderOpen,
  ListChecks,
  Loader2,
  MessageSquarePlus,
  Paperclip,
  Send,
  ShieldAlert,
  Sparkles,
  Terminal,
  User,
  Wrench,
  XCircle,
} from 'lucide-react'
import { useAuth } from '../context/AuthContext'
import AttachmentPicker from '../components/common/AttachmentPicker'
import api from '../lib/api'

const STARTER_PROMPTS = [
  'Build a todo app with auth and tests',
  'Search knowledge base for indexed documents and images',
  'List MCP servers and discovered tools',
  'Query overdue invoices from the database',
]

export default function AgentChatPage() {
  const { user } = useAuth()
  const [sessions, setSessions] = useState([])
  const [activeId, setActiveId] = useState(null)
  const [activeSession, setActiveSession] = useState(null)
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')
  const [expandedTool, setExpandedTool] = useState(null)
  const [selectedFile, setSelectedFile] = useState(null)
  const [fileContent, setFileContent] = useState('')
  const [streamingText, setStreamingText] = useState('')
  const [approving, setApproving] = useState(false)
  const [draftTo, setDraftTo] = useState('')
  const [draftSubject, setDraftSubject] = useState('')
  const [draftBody, setDraftBody] = useState('')
  const [draftAttachments, setDraftAttachments] = useState([])
  const [emailAttachments, setEmailAttachments] = useState([])
  const [uploadingAttachment, setUploadingAttachment] = useState(false)
  const bottomRef = useRef(null)
  const messagesContainerRef = useRef(null)

  async function loadSessions() {
    try {
      const res = await api.listAgentSessions()
      const list = res.sessions || []
      setSessions(list)
      if (!activeId && list.length > 0) {
        setActiveId(list[0].session_id)
      }
    } catch {
      /* backend offline */
    }
  }

  useEffect(() => {
    loadSessions()
  }, [])

  useEffect(() => {
    if (!activeId) return
    let mounted = true
    let timer = null

    async function refresh() {
      try {
        const data = await api.getAgentSession(activeId)
        if (!mounted) return
        setActiveSession(data)
        setSessions((prev) => prev.map((s) => (s.session_id === activeId ? data : s)))
        if (data.status !== 'running' && timer) {
          clearInterval(timer)
          timer = null
          setStreamingText('')
        }
      } catch {
        /* ignore transient errors */
      }
    }

    refresh()
    timer = setInterval(refresh, 1200)
    return () => {
      mounted = false
      if (timer) clearInterval(timer)
    }
  }, [activeId])

  useEffect(() => {
    const el = messagesContainerRef.current
    if (!el) return
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 160
    if (nearBottom || streamingText || sending || activeSession?.status === 'running') {
      el.scrollTop = el.scrollHeight
    }
  }, [activeSession?.messages?.length, streamingText, sending, activeSession?.status])

  async function handleNewSession() {
    setError('')
    setSelectedFile(null)
    setFileContent('')
    try {
      const created = await api.createAgentSession('New Agent Session')
      setSessions((prev) => [created, ...prev])
      setActiveId(created.session_id)
      setActiveSession(created)
    } catch (err) {
      setError(err?.message || 'Unable to create session.')
    }
  }

  function subscribeStream(sessionId, sinceId) {
    try {
      const es = new EventSource(api.getAgentStreamUrl(sessionId, sinceId), { withCredentials: true })
      es.addEventListener('assistant_delta', (ev) => {
        try {
          const d = JSON.parse(ev.data)
          if (d.delta) setStreamingText((prev) => prev + d.delta)
        } catch {
          /* ignore parse */
        }
      })
      const stopEvents = ['turn_complete', 'approval_required', 'error', 'status']
      for (const evName of stopEvents) {
        es.addEventListener(evName, async () => {
          es.close()
          setStreamingText('')
          try {
            const updated = await api.getAgentSession(sessionId)
            setActiveSession(updated)
            setSessions((prev) => prev.map((s) => (s.session_id === sessionId ? updated : s)))
          } catch {
            /* ignore */
          }
        })
      }
      es.onerror = () => {
        es.close()
      }
    } catch {
      /* fallback polling handles updates */
    }
  }

  useEffect(() => {
    const pending = activeSession?.pending_approval
    if (pending?.category === 'send_email') {
      const args = pending.args || {}
      setDraftTo(String(args.to || user?.email || ''))
      setDraftSubject(String(args.subject || ''))
      setDraftBody(String(args.body || ''))
      setDraftAttachments(Array.isArray(args.attachments) ? args.attachments : [])
    }
  }, [activeSession?.pending_approval?.id, user?.email])

  async function handleSend(text = input) {
    const clean = text.trim()
    if (!clean || sending) return
    setError('')
    setSending(true)
    setStreamingText('')

    try {
      let sid = activeId
      if (!sid) {
        const created = await api.createAgentSession(clean.slice(0, 50))
        sid = created.session_id
        setSessions((prev) => [created, ...prev])
        setActiveId(sid)
      }
      const sinceId = activeSession?.events?.length
        ? activeSession.events[activeSession.events.length - 1].id
        : 0
      const updated = await api.sendAgentMessage(sid, clean, true, emailAttachments)
      setEmailAttachments([])
      setActiveSession(updated)
      setSessions((prev) => prev.map((s) => (s.session_id === sid ? updated : s)))
      setInput('')
      subscribeStream(sid, sinceId)
    } catch (err) {
      setError(err?.message || 'Failed to send message.')
    } finally {
      setSending(false)
    }
  }

  async function handleApproval(approved) {
    if (!activeId || approving) return
    setApproving(true)
    setError('')
    try {
      const updatedArgs =
        approved && activeSession?.pending_approval?.category === 'send_email'
          ? {
              to: draftTo,
              subject: draftSubject,
              body: draftBody,
              attachments: draftAttachments.map((a) => ({
                attachment_id: a.attachment_id,
                filename: a.filename,
                content_type: a.content_type,
                size_bytes: a.size_bytes,
                is_image: a.is_image,
              })),
            }
          : null
      const updated = await api.approveAgentAction(activeId, approved, updatedArgs)
      setActiveSession(updated)
      setSessions((prev) => prev.map((s) => (s.session_id === activeId ? updated : s)))
    } catch (err) {
      setError(err?.message || 'Approval decision failed.')
    } finally {
      setApproving(false)
    }
  }

  async function openProjectFile(filePath) {
    if (!activeId) return
    setSelectedFile(filePath)
    try {
      const res = await api.readAgentFile(activeId, filePath)
      setFileContent(res.content || '')
    } catch (err) {
      setFileContent(`// Unable to read file: ${err?.message || 'error'}`)
    }
  }

  async function handleAttachToRag(e) {
    const file = e.target.files?.[0]
    if (!file) return
    setUploadingAttachment(true)
    setError('')
    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const r = new FileReader()
        r.onload = () => resolve(String(r.result || ''))
        r.onerror = () => reject(new Error('Failed to read file.'))
        r.readAsDataURL(file)
      })
      const res = await api.ingestRag({
        filename: file.name,
        content_base64: dataUrl,
        caption_with_vlm: true,
      })
      const docName = res.document?.filename || file.name
      setInput((prev) =>
        prev.trim()
          ? `${prev.trim()} (Search knowledge base including ${docName})`
          : `Search knowledge base for ${docName} and summarize its contents`
      )
    } catch (err) {
      setError(err?.message || 'Failed to upload attachment to RAG.')
    } finally {
      setUploadingAttachment(false)
      e.target.value = ''
    }
  }

  const tasks = activeSession?.tasks || []
  const toolCalls = activeSession?.tool_calls || []
  const messages = activeSession?.messages || []
  const project = activeSession?.generated_project
  const pendingApproval = activeSession?.pending_approval

  return (
    <div className="mx-auto grid max-w-[1440px] grid-cols-1 gap-5 px-4 py-6 sm:px-6 lg:grid-cols-12">
      {/* Left: Conversation History */}
      <aside className="flex flex-col rounded-2xl border border-line bg-[#141512] p-4 lg:col-span-3 lg:h-[calc(100vh-118px)]">
        <button
          onClick={handleNewSession}
          className="mb-4 flex w-full items-center justify-center gap-2 rounded-xl bg-lime px-4 py-2.5 text-xs font-bold text-[#141512] transition hover:brightness-105"
        >
          <MessageSquarePlus size={15} />
          <span>New Agent Chat</span>
        </button>

        <div className="mb-2 text-[10px] font-bold uppercase tracking-[.14em] text-[#73746d]">
          Conversations
        </div>
        <div className="flex-1 space-y-1.5 overflow-y-auto pr-1">
          {sessions.length === 0 ? (
            <p className="py-6 text-center text-xs text-[#6c6d67]">No conversations yet.</p>
          ) : (
            sessions.map((s) => (
              <button
                key={s.session_id}
                onClick={() => {
                  setActiveId(s.session_id)
                  setSelectedFile(null)
                  setFileContent('')
                }}
                className={`w-full rounded-xl border p-3 text-left transition ${
                  s.session_id === activeId
                    ? 'border-lime/40 bg-white/[.04]'
                    : 'border-line/60 bg-[#171815] hover:border-line'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-xs font-medium text-[#eaeae3]">{s.title}</span>
                  <span
                    className={`h-2 w-2 shrink-0 rounded-full ${
                      s.status === 'running'
                        ? 'bg-blue-400 animate-pulse'
                        : s.status === 'awaiting_approval'
                        ? 'bg-amber-400 animate-pulse'
                        : s.status === 'failed'
                        ? 'bg-red-400'
                        : 'bg-lime'
                    }`}
                  />
                </div>
                <div className="mt-1 flex items-center justify-between font-mono text-[10px] text-[#70716b]">
                  <span>{s.session_id}</span>
                  <span>{s.messages?.length || 0} msgs</span>
                </div>
              </button>
            ))
          )}
        </div>
      </aside>

      {/* Center: Antigravity Chat & Tool-Call Stream */}
      <section className="flex flex-col rounded-2xl border border-line bg-[#141512] lg:col-span-6 lg:h-[calc(100vh-118px)]">
        <div className="flex items-center justify-between border-b border-line px-5 py-3.5">
          <div className="flex items-center gap-2.5">
            <span
              className={`grid h-8 w-8 place-items-center rounded-lg bg-lime/10 text-lime ${
                sending || activeSession?.status === 'running' ? 'ring-1 ring-lime/40' : ''
              }`}
            >
              <Sparkles
                size={16}
                className={
                  sending || activeSession?.status === 'running'
                    ? 'animate-spin [animation-duration:2.2s]'
                    : ''
                }
              />
            </span>
            <div>
              <h1 className="text-sm font-bold text-white">Autonomous Agent Workspace</h1>
              <p className="text-[11px] text-[#85867f]">
                Plan → Execute → Observe → Revise loop with sandboxed coding & tools
              </p>
            </div>
          </div>
          {(sending || activeSession?.status === 'running') && (
            <span className="inline-flex items-center gap-1.5 rounded-full border border-lime/25 bg-lime/10 px-3 py-1 text-[10px] font-semibold text-lime">
              <Sparkles size={12} className="animate-spin [animation-duration:2s]" />
              Generating response...
            </span>
          )}
        </div>

        {/* Messages */}
        <div ref={messagesContainerRef} className="flex-1 space-y-4 overflow-y-auto p-5">
          {messages.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center text-center">
              <Bot size={34} className="mb-3 text-lime/70" />
              <h2 className="text-base font-semibold text-white">
                Give AGEN-X a high-level goal
              </h2>
              <p className="mt-1 max-w-md text-xs leading-5 text-[#85867f]">
                Describe a full software project to scaffold and test, or ask me to search, query data, or send emails.
              </p>
              <div className="mt-5 grid max-w-lg gap-2 sm:grid-cols-2">
                {STARTER_PROMPTS.map((p) => (
                  <button
                    key={p}
                    onClick={() => handleSend(p)}
                    className="rounded-xl border border-line bg-[#181916] p-3 text-left text-[11px] text-[#d6d6cf] transition hover:border-lime/40 hover:text-white"
                  >
                    {p}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((m) => (
              <div
                key={m.id}
                className={`flex gap-3 ${m.role === 'user' ? 'justify-end' : 'justify-start'}`}
              >
                {m.role !== 'user' && (
                  <span className="mt-1 grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-lime/15 text-lime">
                    <Bot size={14} />
                  </span>
                )}
                <div
                  className={`max-w-[85%] rounded-2xl px-4 py-3 text-xs leading-relaxed ${
                    m.role === 'user'
                      ? 'bg-lime text-[#141512] font-medium'
                      : m.error
                      ? 'border border-red-400/30 bg-red-950/20 text-red-200'
                      : 'border border-line bg-[#191a17] text-[#e6e6de]'
                  }`}
                >
                  <pre className="whitespace-pre-wrap font-sans">{m.content}</pre>
                </div>
                {m.role === 'user' && (
                  <span className="mt-1 grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-[#2a2b25] text-[#d6d6cf]">
                    <User size={14} />
                  </span>
                )}
              </div>
            ))
          )}

          {(sending || activeSession?.status === 'running') && !streamingText && (
            <div className="flex gap-3 justify-start">
              <span className="mt-1 grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-lime/15 text-lime ring-1 ring-lime/30">
                <Sparkles size={15} className="animate-spin [animation-duration:2s]" />
              </span>
              <div className="max-w-[85%] rounded-2xl border border-lime/25 bg-[#191a17] px-4 py-3 text-xs leading-relaxed text-[#d6d6cf]">
                <div className="flex items-center gap-2">
                  <span className="font-medium text-lime">Generating response</span>
                  <span className="inline-flex gap-1">
                    <span className="h-1.5 w-1.5 rounded-full bg-lime/80 animate-bounce [animation-delay:0ms]" />
                    <span className="h-1.5 w-1.5 rounded-full bg-lime/80 animate-bounce [animation-delay:150ms]" />
                    <span className="h-1.5 w-1.5 rounded-full bg-lime/80 animate-bounce [animation-delay:300ms]" />
                  </span>
                </div>
                {tasks.find((t) => t.status === 'in_progress')?.title && (
                  <p className="mt-1 text-[11px] text-[#9b9c95]">
                    {tasks.find((t) => t.status === 'in_progress').title}
                  </p>
                )}
              </div>
            </div>
          )}

          {streamingText && (
            <div className="flex gap-3 justify-start">
              <span className="mt-1 grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-lime/15 text-lime ring-1 ring-lime/30">
                <Sparkles size={15} className="animate-spin [animation-duration:2s]" />
              </span>
              <div className="max-w-[85%] rounded-2xl border border-lime/30 bg-[#191a17] px-4 py-3 text-xs leading-relaxed text-[#e6e6de]">
                <pre className="whitespace-pre-wrap font-sans">{streamingText}</pre>
              </div>
            </div>
          )}

          {/* Destructive / External Action Permission Gate */}
          {pendingApproval && (
            <div className="rounded-2xl border-2 border-amber-400/35 bg-[#1b1a12] p-4">
              <div className="flex items-start gap-3">
                <ShieldAlert size={18} className="mt-0.5 shrink-0 text-amber-300" />
                <div className="flex-1">
                  <h3 className="text-xs font-bold uppercase tracking-wider text-amber-300">
                    {pendingApproval.category === 'send_email'
                      ? 'Email Draft Ready — Approval Required Before Sending'
                      : `Permission Required: ${pendingApproval.category}`}
                  </h3>
                  <p className="mt-1 text-xs text-[#deded7]">
                    {pendingApproval.category === 'send_email'
                      ? 'Review or edit the recipient, subject, and formatted email body below before sending.'
                      : pendingApproval.reason}
                  </p>
                  {pendingApproval.category === 'send_email' ? (
                    <div className="mt-3 space-y-2.5 rounded-xl border border-line bg-[#11120f] p-3">
                      <div>
                        <label className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-[#9c9d96]">
                          To
                        </label>
                        <input
                          type="email"
                          value={draftTo}
                          onChange={(e) => setDraftTo(e.target.value)}
                          className="w-full rounded-lg border border-line bg-[#171815] px-2.5 py-1.5 text-xs text-[#efefe9] outline-none focus:border-lime/50"
                        />
                      </div>
                      <div>
                        <label className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-[#9c9d96]">
                          Subject
                        </label>
                        <input
                          type="text"
                          value={draftSubject}
                          onChange={(e) => setDraftSubject(e.target.value)}
                          className="w-full rounded-lg border border-line bg-[#171815] px-2.5 py-1.5 text-xs font-medium text-[#efefe9] outline-none focus:border-lime/50"
                        />
                      </div>
                      <div>
                        <label className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-[#9c9d96]">
                          Formatted Body
                        </label>
                        <textarea
                          rows={7}
                          value={draftBody}
                          onChange={(e) => setDraftBody(e.target.value)}
                          className="w-full resize-y rounded-lg border border-line bg-[#171815] px-2.5 py-2 text-xs leading-relaxed text-[#ecece5] outline-none focus:border-lime/50"
                        />
                      </div>
                      <div>
                        <label className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-[#9c9d96]">
                          Attachments (Files &amp; Images)
                        </label>
                        <AttachmentPicker
                          attachments={draftAttachments}
                          onChange={setDraftAttachments}
                          label="Attach file or image"
                        />
                      </div>
                    </div>
                  ) : (
                    <pre className="mt-2 overflow-x-auto rounded-lg bg-[#11120f] p-2 font-mono text-[10px] text-[#aaa]">
                      {JSON.stringify(pendingApproval.args, null, 2)}
                    </pre>
                  )}
                  <div className="mt-3 flex gap-2">
                    <button
                      onClick={() => handleApproval(true)}
                      disabled={approving}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-lime px-3.5 py-1.5 text-xs font-bold text-[#141512] hover:brightness-105 disabled:opacity-50"
                    >
                      <Check size={13} />{' '}
                      {pendingApproval.category === 'send_email'
                        ? 'Approve & Send Email'
                        : 'Approve & Execute'}
                    </button>
                    <button
                      onClick={() => handleApproval(false)}
                      disabled={approving}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-red-500/40 bg-red-950/20 px-3.5 py-1.5 text-xs font-semibold text-red-300 hover:bg-red-950/40"
                    >
                      <XCircle size={13} /> Reject
                    </button>
                  </div>
                </div>
              </div>
            </div>
          )}

          <div ref={bottomRef} />
        </div>

        {/* Input */}
        <form
          onSubmit={(e) => {
            e.preventDefault()
            handleSend()
          }}
          className="border-t border-line p-4"
        >
          {error && <p className="mb-2 text-xs text-red-300">{error}</p>}
          <div className="mb-2">
            <AttachmentPicker
              attachments={emailAttachments}
              onChange={setEmailAttachments}
              compact
              label="Attach file/image to send with email"
            />
          </div>
          <div className="flex items-end gap-2 rounded-xl border border-[#373931] bg-[#191a17] p-2 focus-within:border-lime/40">
            <label
              title="Upload document, code, or image to Multimodal RAG"
              className="grid h-9 w-9 shrink-0 cursor-pointer place-items-center rounded-lg border border-line bg-[#141512] text-[#b6b7af] hover:border-lime/40 hover:text-lime"
            >
              {uploadingAttachment ? <Loader2 size={15} className="animate-spin" /> : <Paperclip size={15} />}
              <input
                type="file"
                accept=".pdf,.docx,.pptx,.xlsx,.csv,.txt,.md,.json,.py,.js,.ts,.png,.jpg,.jpeg,.webp"
                onChange={handleAttachToRag}
                className="hidden"
              />
            </label>
            <textarea
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault()
                  handleSend()
                }
              }}
              placeholder="Ask AGEN-X to build a project, query Multimodal RAG docs/images, invoke MCP tools, or send an email..."
              className="flex-1 resize-none bg-transparent px-2 py-1.5 text-xs text-white outline-none placeholder:text-[#666760]"
            />
            <button
              type="submit"
              disabled={sending || !input.trim()}
              className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-lime text-[#141512] transition hover:brightness-105 disabled:opacity-50"
            >
              {sending ? <Loader2 size={15} className="animate-spin" /> : <Send size={15} />}
            </button>
          </div>
        </form>
      </section>

      {/* Right: Task Progress, Tool Calls & Generated Project Files */}
      <aside className="flex flex-col gap-4 lg:col-span-3 lg:h-[calc(100vh-118px)] lg:overflow-y-auto">
        {/* Live Task Checklist */}
        <div className="rounded-2xl border border-line bg-[#141512] p-4">
          <div className="mb-3 flex items-center justify-between">
            <span className="flex items-center gap-2 text-xs font-bold text-white">
              <ListChecks size={14} className="text-lime" />
              Agent Task List
            </span>
            <span className="font-mono text-[10px] text-[#73746d]">{tasks.length} steps</span>
          </div>
          {tasks.length === 0 ? (
            <p className="text-[11px] text-[#6d6e67]">Task checklist appears when the agent starts planning.</p>
          ) : (
            <div className="space-y-2">
              {tasks.map((t, i) => (
                <div
                  key={t.id || i}
                  className="flex items-start gap-2 rounded-lg border border-line/60 bg-[#171815] p-2.5 text-[11px]"
                >
                  {t.status === 'done' ? (
                    <CheckCircle2 size={14} className="mt-0.5 shrink-0 text-lime" />
                  ) : t.status === 'in_progress' ? (
                    <Loader2 size={14} className="mt-0.5 shrink-0 animate-spin text-blue-400" />
                  ) : t.status === 'failed' ? (
                    <XCircle size={14} className="mt-0.5 shrink-0 text-red-400" />
                  ) : t.status === 'blocked' ? (
                    <ShieldAlert size={14} className="mt-0.5 shrink-0 text-amber-400" />
                  ) : (
                    <span className="mt-1 h-2.5 w-2.5 shrink-0 rounded-full border border-[#555]" />
                  )}
                  <span className="text-[#deded7]">{t.title}</span>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Tool-Call Visibility */}
        <div className="rounded-2xl border border-line bg-[#141512] p-4">
          <div className="mb-3 flex items-center justify-between">
            <span className="flex items-center gap-2 text-xs font-bold text-white">
              <Wrench size={14} className="text-lime" />
              Tool Calls ({toolCalls.length})
            </span>
          </div>
          {toolCalls.length === 0 ? (
            <p className="text-[11px] text-[#6d6e67]">No tool executions yet.</p>
          ) : (
            <div className="max-h-[260px] space-y-2 overflow-y-auto pr-1">
              {toolCalls.map((tc) => {
                const isOpen = expandedTool === tc.id
                return (
                  <div key={tc.id} className="rounded-lg border border-line/60 bg-[#171815]">
                    <button
                      onClick={() => setExpandedTool(isOpen ? null : tc.id)}
                      className="flex w-full items-center justify-between px-3 py-2 text-left text-[11px]"
                    >
                      <span className="flex items-center gap-2 font-mono text-[#e1e1da]">
                        <Terminal size={12} className="text-lime" />
                        {tc.tool}
                      </span>
                      <span className="flex items-center gap-1.5 text-[10px]">
                        <span className={tc.status === 'failed' ? 'text-red-400' : 'text-emerald-400'}>
                          {tc.duration_ms ? `${tc.duration_ms}ms` : tc.status}
                        </span>
                        {isOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                      </span>
                    </button>
                    {isOpen && (
                      <div className="border-t border-line/50 p-2.5 font-mono text-[10px] text-[#aaa] space-y-1.5">
                        <div>
                          <span className="text-[#777]">Args:</span>
                          <pre className="mt-0.5 overflow-x-auto">{JSON.stringify(tc.args, null, 2)}</pre>
                        </div>
                        {tc.result && (
                          <div>
                            <span className="text-lime">Result:</span>
                            <pre className="mt-0.5 max-h-28 overflow-auto">
                              {JSON.stringify(tc.result, null, 2)}
                            </pre>
                          </div>
                        )}
                        {tc.error && <div className="text-red-300">Error: {tc.error}</div>}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </div>

        {/* Generated Project Explorer */}
        {project && (
          <div className="rounded-2xl border border-lime/25 bg-[#141512] p-4">
            <div className="mb-2 flex items-center justify-between">
              <span className="flex items-center gap-2 text-xs font-bold text-white">
                <FolderOpen size={14} className="text-lime" />
                {project.name}
              </span>
              <span
                className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                  project.tests_passed
                    ? 'bg-emerald-500/15 text-emerald-400'
                    : 'bg-red-500/15 text-red-400'
                }`}
              >
                {project.tests_passed ? 'Tests Passed' : 'Tests Failed'}
              </span>
            </div>
            <div className="space-y-1">
              {(project.files || []).map((f) => (
                <button
                  key={f}
                  onClick={() => openProjectFile(f)}
                  className={`flex w-full items-center gap-2 rounded-md px-2 py-1 text-left font-mono text-[11px] transition ${
                    selectedFile === f
                      ? 'bg-lime/15 text-lime'
                      : 'text-[#b5b6ad] hover:bg-white/[.04]'
                  }`}
                >
                  <FileCode size={12} />
                  <span className="truncate">{f}</span>
                </button>
              ))}
            </div>
            {selectedFile && (
              <div className="mt-3 rounded-lg border border-line bg-[#0d0e0c] p-2.5">
                <div className="mb-1 flex items-center gap-1.5 font-mono text-[10px] text-lime">
                  <Code2 size={11} />
                  {selectedFile}
                </div>
                <pre className="max-h-48 overflow-auto font-mono text-[10px] text-[#d6d6cf]">
                  {fileContent}
                </pre>
              </div>
            )}
          </div>
        )}
      </aside>
    </div>
  )
}
