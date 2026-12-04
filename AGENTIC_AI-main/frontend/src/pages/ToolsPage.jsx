import { useEffect, useState } from 'react'
import { Activity, Database, FileCode2, GitBranch, Globe2, Layers, Lock, Mail, Plug, RefreshCw, Shield, ShieldCheck, Table2, Terminal, TrainFront, Zap } from 'lucide-react'
import StatusBadge from '../components/common/StatusBadge'
import api from '../lib/api'

const ICONS = {
  email: Mail,
  spreadsheet: Table2,
  database: Database,
  web_search: Globe2,
  filesystem: FileCode2,
  shell: Terminal,
  github: GitBranch,
  rag: Layers,
  mcp: Plug,
  railway: TrainFront,
}

const GATED_RISK = {
  email: 'Approval gated (send_email)',
  filesystem: 'Sandboxed root + delete_file gated',
  shell: 'Sandboxed cwd + destructive/force-push gated',
  github: 'Token-scoped + fork-only PRs',
  database: 'SQLite + DELETE/DROP gated',
  rag: 'Multimodal RAG + safe root guards',
  mcp: 'MCP client/server + remote destructive gated',
  railway: 'Governed Tatkal payment + human CAPTCHA handoff',
}

export default function ToolsPage() {
  const [tools, setTools] = useState([])
  const [audit, setAudit] = useState({ integrity_ok: true, entries: [] })
  const [loading, setLoading] = useState(false)

  async function loadAll() {
    setLoading(true)
    try {
      const [toolsRes, auditRes] = await Promise.all([api.listTools(), api.getAuditLogs(null, 50)])
      setTools(toolsRes?.details || [])
      setAudit(auditRes || { integrity_ok: true, entries: [] })
    } catch {
      /* offline */
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadAll()
  }, [])

  return (
    <div className="mx-auto max-w-[1160px] px-5 pb-16 pt-10 sm:px-8">
      <div className="mb-8 flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2 text-[10px] font-bold tracking-[.16em] text-lime">
            <Zap size={13} />TOOL LAYER & SAFETY
          </div>
          <h1 className="font-display text-3xl font-semibold tracking-tight text-[#eee]">
            Tools, Sandbox & Audit Log
          </h1>
          <p className="mt-2 max-w-xl text-sm leading-6 text-[#85867f]">
            Registered agent tools, destructive-action safety gates, and hash-chained execution audit logs.
          </p>
        </div>
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-2 rounded-full border border-line bg-[#171815] px-3 py-2">
            <Activity size={13} className="text-lime" />
            <span className="text-[11px] text-[#aaa]">{tools.length} registered tools</span>
          </div>
          <button
            onClick={loadAll}
            className="inline-flex items-center gap-1.5 rounded-full border border-line bg-[#171815] px-3 py-2 text-[11px] text-[#ccc] hover:border-lime/40"
          >
            <RefreshCw size={12} className={loading ? 'animate-spin text-lime' : ''} />
            Refresh
          </button>
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {tools.map((tool) => {
          const Icon = ICONS[tool.name] || Zap
          return (
            <article
              key={tool.name}
              className="rounded-2xl border border-line bg-[#171815] p-5 transition hover:border-[#414239]"
            >
              <div className="mb-4 flex items-start justify-between">
                <span className="grid h-10 w-10 place-items-center rounded-xl border border-line bg-[#1d1e1a] text-lime">
                  <Icon size={18} />
                </span>
                <StatusBadge status={tool.status || 'CONNECTED'} />
              </div>
              <p className="font-display text-base font-semibold text-[#e8e8e1]">{tool.name}</p>
              <p className="mt-1 font-mono text-[10px] text-[#85867f]">
                Inputs: {(tool.input_fields || []).join(', ') || 'none'}
              </p>
              <div className="mt-4 flex items-center gap-2 border-t border-line pt-3 text-[11px] text-[#a2a39b]">
                <Shield size={13} className="shrink-0 text-lime" />
                <span>{GATED_RISK[tool.name] || 'Contract verified'}</span>
              </div>
            </article>
          )
        })}
      </div>

      {/* Hash-chained Audit Log */}
      <section className="mt-10 rounded-2xl border border-line bg-[#141512] p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Lock size={15} className="text-lime" />
            <h2 className="text-sm font-bold text-white">Tamper-Evident Audit Log</h2>
          </div>
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[10px] font-bold ${
              audit.integrity_ok
                ? 'bg-emerald-500/15 text-emerald-400'
                : 'bg-red-500/15 text-red-400'
            }`}
          >
            <ShieldCheck size={12} />
            {audit.integrity_ok ? 'SHA-256 Chain Verified' : 'Integrity Warning'}
          </span>
        </div>

        {audit.entries.length === 0 ? (
          <p className="py-8 text-center text-xs text-[#6f7069]">No audit events recorded yet.</p>
        ) : (
          <div className="max-h-[360px] divide-y divide-line overflow-y-auto font-mono text-[11px]">
            {audit.entries.map((entry, idx) => (
              <div key={idx} className="flex flex-col gap-1 py-2.5 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0">
                  <span className="text-lime">{entry.event?.type || 'event'}</span>
                  <span className="mx-2 text-[#555]">|</span>
                  <span className="text-[#aaa]">run={entry.run_id}</span>
                  <span className="mx-2 text-[#555]">|</span>
                  <span className="text-[#d6d6cf]">{JSON.stringify(entry.event)}</span>
                </div>
                <span className="shrink-0 text-[10px] text-[#6d6e67]">
                  {String(entry.entry_hash || '').slice(0, 12)}…
                </span>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
