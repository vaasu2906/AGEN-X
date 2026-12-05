import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowDownRight, ArrowRight, ArrowUpRight, Clock3, FileText, Mail, Plus, Search, Sparkles, Zap } from 'lucide-react'
import Button from '../components/common/Button'
import AttachmentPicker from '../components/common/AttachmentPicker'
import StatusBadge from '../components/common/StatusBadge'
import { useAuth } from '../context/AuthContext'
import api, { transformRunToWorkflow } from '../lib/api'
import { templates } from '../mock/mockData'
import { validateEmail, validatePromptGoal } from '../lib/security'

const templateIcons = { file: FileText, mail: Mail, search: Search }

function formatDate(date) {
  return new Date(date).toLocaleDateString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}

export default function DashboardPage({ workflows, onCreateWorkflow }) {
  const { user } = useAuth()
  const [prompt, setPrompt] = useState('')
  const [recipientEmail, setRecipientEmail] = useState(() => user?.email || '')
  const [attachments, setAttachments] = useState([])
  const [requireEmailApproval, setRequireEmailApproval] = useState(true)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const navigate = useNavigate()

  useEffect(() => {
    if (user?.email) {
      setRecipientEmail((prev) => (prev ? prev : user.email))
    }
  }, [user?.email])

  async function execute(goal = prompt) {
    if (loading) return
    const check = validatePromptGoal(goal, { min: 3, max: 4000 })
    if (!check.valid) {
      setError(check.error)
      return
    }

    let validatedRecipient
    if (recipientEmail.trim()) {
      const emailCheck = validateEmail(recipientEmail)
      if (!emailCheck.valid) {
        setError(emailCheck.error)
        return
      }
      validatedRecipient = emailCheck.value
    }

    setError('')
    setLoading(true)

    try {
      const runData = await api.createRun(
        check.value,
        validatedRecipient,
        requireEmailApproval,
        attachments,
      )
      if (runData && runData.run_id) {
        setAttachments([])
        const liveWorkflow = transformRunToWorkflow(runData)
        onCreateWorkflow(liveWorkflow)
        navigate(`/workflow/${liveWorkflow.id}`)
        return
      }
      setError('Backend did not return a valid workflow run.')
    } catch (backendErr) {
      setError(backendErr?.message || 'Workflow execution failed.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="mx-auto max-w-[1120px] px-5 pb-16 pt-12 sm:px-8 sm:pt-[68px]">
      <div className="mb-10 text-center">
        <div className="mb-4 inline-flex items-center gap-2 rounded-full border border-lime/15 bg-lime/[.055] px-3 py-1.5 text-[10px] font-semibold tracking-[.12em] text-lime"><Sparkles size={12} />YOUR AI WORKSPACE</div>
        <h1 className="font-display text-3xl font-semibold tracking-[-.04em] text-[#eee] sm:text-[42px]">What can I help you <span className="text-lime">automate?</span></h1>
        <p className="mt-3 text-sm text-[#85867f]">Describe a task. Your agents will plan, execute, and verify it.</p>
      </div>
      <form className="mx-auto max-w-[760px]" onSubmit={(e) => { e.preventDefault(); execute() }}>
        <div className="rounded-[20px] border border-[#373931] bg-[#191a17] p-3 shadow-[0_10px_50px_rgba(0,0,0,.15)] transition focus-within:border-lime/40 focus-within:shadow-[0_0_30px_rgba(210,243,107,.035)]">
          <textarea
            value={prompt}
            maxLength={4000}
            onChange={(e) => {
              setPrompt(e.target.value)
              if (error) setError('')
            }}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); execute() } }}
            placeholder="Describe what you want the agent to do (e.g. Write a full email asking to review my resume)..."
            rows={3}
            className="min-h-[90px] w-full resize-y bg-transparent px-3 pt-2 text-[14px] leading-6 text-[#ecece5] outline-none placeholder:text-[#666760]"
          />
          <div className="mt-2 flex items-center gap-2 border-t border-line/60 px-3 pt-2.5">
            <Mail size={14} className="shrink-0 text-[#888981]" />
            <input
              type="email"
              maxLength={254}
              value={recipientEmail}
              onChange={(e) => {
                setRecipientEmail(e.target.value)
                if (error) setError('')
              }}
              aria-label="Recipient email"
              placeholder="Recipient email"
              className="w-full bg-transparent text-xs text-[#ecece5] outline-none placeholder:text-[#666760]"
            />
          </div>
          <div className="mt-2 border-t border-line/60 px-3 pt-2.5">
            <AttachmentPicker
              attachments={attachments}
              onChange={setAttachments}
              label="Attach file / image for email"
            />
          </div>
          <div className="mt-2 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-3">
            <label className="flex cursor-pointer items-center gap-2 px-2 text-[11px] text-[#9b9c94]">
              <input
                type="checkbox"
                checked={requireEmailApproval}
                onChange={(e) => setRequireEmailApproval(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-line bg-[#11120f] accent-lime"
              />
              <span>Review &amp; approve formatted email draft before sending</span>
            </label>
            <Button type="submit" className="px-4 py-2.5" loading={loading}>Execute workflow<ArrowRight size={15} /></Button>
          </div>
        </div>
        {error && <p role="alert" className="mt-2 text-center text-xs text-red-300">{error}</p>}
        <p className="mt-2 text-center text-[10px] text-[#61625c]">Press <kbd className="rounded border border-line px-1.5 py-0.5 font-mono text-[9px]">Enter</kbd> to run · <kbd className="rounded border border-line px-1.5 py-0.5 font-mono text-[9px]">Shift + Enter</kbd> for a new line</p>
      </form>

      <section className="mx-auto mt-12 max-w-[900px]">
        <div className="mb-4 flex items-center justify-between"><div><h2 className="text-[13px] font-semibold text-[#deded7]">Start with a template</h2><p className="mt-1 text-[11px] text-[#777871]">A little inspiration for your first workflow</p></div><span className="hidden text-[10px] text-[#666760] sm:block">3 QUICK STARTS</span></div>
        <div className="grid gap-3 md:grid-cols-3">
          {templates.map((template) => { const Icon = templateIcons[template.icon]; return <button key={template.title} onClick={() => execute(template.prompt)} className="group rounded-2xl border border-line bg-[#171815] p-4 text-left transition hover:-translate-y-0.5 hover:border-[#4b4c42] hover:bg-[#1a1b18]">
            <span className="mb-4 grid h-9 w-9 place-items-center rounded-xl border border-lime/10 bg-lime/[.055] text-lime"><Icon size={16} /></span>
            <span className="mb-1.5 block text-[12px] font-semibold text-[#e1e1da]">{template.title}</span>
            <span className="block text-[11px] leading-[1.65] text-[#82837c]">{template.description}</span>
            <span className="mt-4 flex items-center gap-1 text-[10px] font-semibold text-[#a5a69e] transition group-hover:text-lime">Use template<ArrowRight size={11} className="transition group-hover:translate-x-0.5" /></span>
          </button> })}
        </div>
      </section>

      <section className="mx-auto mt-12 max-w-[900px]">
        <div className="mb-4 flex items-end justify-between"><div><div className="mb-1 flex items-center gap-2"><Clock3 size={13} className="text-[#92938b]" /><h2 className="text-[13px] font-semibold text-[#deded7]">Recent runs</h2></div><p className="text-[11px] text-[#777871]">Pick up where you left off</p></div><button onClick={() => navigate('/history')} className="flex items-center gap-1 text-[11px] font-medium text-[#9c9d96] hover:text-lime">View all<ArrowRight size={12} /></button></div>
        <div className="overflow-hidden rounded-2xl border border-line bg-[#171815]">
          {workflows.length === 0 ? <div className="flex flex-col items-center py-10 text-center"><span className="mb-3 grid h-10 w-10 place-items-center rounded-xl bg-white/[.04] text-[#787972]"><Plus size={18} /></span><p className="text-sm text-[#d4d4cd]">No workflows yet</p><p className="mt-1 text-xs text-[#777871]">Your runs will show up here.</p></div> : workflows.slice(0, 3).map((workflow, index) => <button key={workflow.id} onClick={() => navigate(`/workflow/${workflow.id}`)} className={`flex w-full items-center gap-4 px-4 py-4 text-left transition hover:bg-white/[.025] sm:px-5 ${index > 0 ? 'border-t border-line' : ''}`}>
            <span className={`hidden h-8 w-8 shrink-0 place-items-center rounded-lg sm:grid ${workflow.status === 'FAILED' ? 'bg-red-400/10 text-red-300' : 'bg-lime/[.07] text-lime'}`}>{workflow.status === 'FAILED' ? <ArrowDownRight size={15} /> : <ArrowUpRight size={15} />}</span>
            <span className="min-w-0 flex-1"><span className="block truncate text-[12px] font-medium text-[#dfdfd8]">{workflow.goal}</span><span className="mt-1 block font-mono text-[9px] text-[#6c6d67]">{workflow.id} · {formatDate(workflow.createdAt)}</span></span>
            <StatusBadge status={workflow.status} /><span className="hidden text-[10px] text-[#777871] md:block">{workflow.tokens.toLocaleString()} tokens</span><ArrowRight size={14} className="text-[#6b6c65]" />
          </button>)}
        </div>
      </section>
    </div>
  )
}
