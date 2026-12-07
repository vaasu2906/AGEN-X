import { useEffect, useState } from 'react'
import { CheckCircle2, Cpu, RefreshCw, Save, Wifi, WifiOff } from 'lucide-react'
import api from '../lib/api'

const PROVIDERS = [
  { id: 'auto', label: 'Auto (Sovereign Priority Chain)', hint: 'Tries Ollama -> vLLM -> OpenAI-Compatible -> GitHub Models/Anthropic fallback' },
  { id: 'hermes', label: 'Hermes 3 (Local Ollama or Hosted Endpoint)', hint: 'Routes directly to Hermes 3 via Ollama or HERMES_BASE_URL' },
  { id: 'ollama', label: 'Ollama (Local Open-Weight Models)', hint: 'Uses local Ollama /v1/chat/completions' },
  { id: 'vllm', label: 'vLLM (High-Throughput Local Server)', hint: 'Uses local vLLM /v1/chat/completions' },
  { id: 'openai_compatible', label: 'OpenAI-Compatible Endpoint', hint: 'Any OpenAI-compatible API endpoint + bearer key' },
  { id: 'github_models', label: 'GitHub Models (Free via GitHub PAT)', hint: 'Uses models.github.ai (e.g. openai/gpt-4o, openai/gpt-4o-mini) with GitHub token' },
  { id: 'anthropic', label: 'Anthropic Claude', hint: 'Uses Anthropic Messages API via ANTHROPIC_API_KEY' },
]

export default function SettingsPage() {
  const [form, setForm] = useState({
    active_provider: 'auto',
    model: '',
    ollama_base_url: 'http://localhost:11434/v1',
    vllm_base_url: 'http://localhost:8000/v1',
    hermes_base_url: '',
    hermes_model: 'hermes3:8b',
    openai_base_url: 'https://api.openai.com/v1',
    openai_model: 'gpt-4o-mini',
    github_models_base_url: 'https://models.github.ai/inference',
    github_models_model: 'openai/gpt-4o-mini',
    anthropic_model: 'claude-sonnet-4-6',
    allow_cloud_fallback: false,
    temperature: 0.2,
    openai_api_key: '',
    github_models_api_key: '',
    hermes_api_key: '',
    anthropic_api_key: '',
    rag_embedding_provider: 'auto',
    rag_embedding_model: 'nomic-embed-text',
    rag_vision_provider: 'auto',
    rag_vision_model: 'llava',
    rag_rerank_enabled: false,
    rag_rerank_model: 'hermes3:8b',
  })
  const [keyFlags, setKeyFlags] = useState({})
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [statusMsg, setStatusMsg] = useState('')
  const [testResult, setTestResult] = useState(null)
  const [ollamaStatus, setOllamaStatus] = useState(null)
  const [startingOllama, setStartingOllama] = useState(false)

  async function refreshOllamaStatus() {
    try {
      const st = await api.getOllamaStatus()
      setOllamaStatus(st)
    } catch {
      /* offline */
    }
  }

  async function handleStartOllama() {
    setStartingOllama(true)
    try {
      const st = await api.startOllama()
      setOllamaStatus(st)
    } catch (err) {
      setOllamaStatus({ running: false, error: err?.message || 'Failed to start Ollama.' })
    } finally {
      setStartingOllama(false)
    }
  }

  useEffect(() => {
    async function load() {
      try {
        const cfg = await api.getLlmSettings()
        setForm((prev) => ({
          ...prev,
          active_provider: cfg.active_provider || 'auto',
          model: cfg.model || '',
          ollama_base_url: cfg.ollama_base_url || prev.ollama_base_url,
          vllm_base_url: cfg.vllm_base_url || prev.vllm_base_url,
          hermes_base_url: cfg.hermes_base_url || '',
          hermes_model: cfg.hermes_model || 'hermes3:8b',
          openai_base_url: cfg.openai_base_url || prev.openai_base_url,
          openai_model: cfg.openai_model || 'gpt-4o-mini',
          github_models_base_url: cfg.github_models_base_url || prev.github_models_base_url,
          github_models_model: cfg.github_models_model || 'openai/gpt-4o-mini',
          anthropic_model: cfg.anthropic_model || 'claude-sonnet-4-6',
          allow_cloud_fallback: Boolean(cfg.allow_cloud_fallback),
          temperature: cfg.temperature ?? 0.2,
          rag_embedding_provider: cfg.rag_embedding_provider || 'auto',
          rag_embedding_model: cfg.rag_embedding_model || 'nomic-embed-text',
          rag_vision_provider: cfg.rag_vision_provider || 'auto',
          rag_vision_model: cfg.rag_vision_model || 'llava',
          rag_rerank_enabled: Boolean(cfg.rag_rerank_enabled),
          rag_rerank_model: cfg.rag_rerank_model || 'hermes3:8b',
        }))
        setKeyFlags({
          openai: cfg.has_openai_key,
          github_models: cfg.has_github_models_key,
          hermes: cfg.has_hermes_key,
          anthropic: cfg.has_anthropic_key,
        })
        refreshOllamaStatus()
      } catch {
        /* offline */
      }
    }
    load()
  }, [])

  async function handleSave(e) {
    e.preventDefault()
    setSaving(true)
    setStatusMsg('')
    try {
      const payload = { ...form }
      if (!payload.openai_api_key) delete payload.openai_api_key
      if (!payload.github_models_api_key) delete payload.github_models_api_key
      if (!payload.hermes_api_key) delete payload.hermes_api_key
      if (!payload.anthropic_api_key) delete payload.anthropic_api_key
      const updated = await api.updateLlmSettings(payload)
      setKeyFlags({
        openai: updated.has_openai_key,
        github_models: updated.has_github_models_key,
        hermes: updated.has_hermes_key,
        anthropic: updated.has_anthropic_key,
      })
      setForm((prev) => ({
        ...prev,
        openai_api_key: '',
        github_models_api_key: '',
        hermes_api_key: '',
        anthropic_api_key: '',
      }))
      setStatusMsg('LLM provider settings saved.')
    } catch (err) {
      setStatusMsg(err?.message || 'Failed to save settings.')
    } finally {
      setSaving(false)
    }
  }

  async function handleTest() {
    setTesting(true)
    setTestResult(null)
    try {
      const res = await api.testLlmConnection()
      setTestResult(res)
    } catch (err) {
      setTestResult({ connected: false, error: err?.message || 'Connection test failed.' })
    } finally {
      setTesting(false)
    }
  }

  return (
    <div className="mx-auto max-w-[920px] px-5 pb-16 pt-10 sm:px-8">
      <div className="mb-8">
        <div className="mb-2 flex items-center gap-2 text-[10px] font-bold tracking-[.16em] text-lime">
          <Cpu size={13} />MODEL PROVIDERS
        </div>
        <h1 className="font-display text-3xl font-semibold tracking-tight text-[#eee]">
          Pluggable LLM Settings
        </h1>
        <p className="mt-2 text-sm text-[#85867f]">
          Switch between Hermes, Ollama, vLLM, OpenAI-compatible endpoints, or Anthropic without modifying code. API keys stay strictly in environment variables or session memory.
        </p>
      </div>

      {/* Live Local Ollama Status */}
      <div className="mb-6 flex flex-col justify-between gap-3 rounded-2xl border border-line bg-[#141512] p-4 sm:flex-row sm:items-center">
        <div>
          <div className="flex items-center gap-2 text-xs font-semibold text-[#eee]">
            <span
              className={`h-2.5 w-2.5 rounded-full ${
                ollamaStatus?.running ? 'bg-lime' : 'bg-red-400'
              }`}
            />
            <span>
              Local Ollama:{' '}
              {ollamaStatus == null
                ? 'Checking...'
                : ollamaStatus.running
                  ? `Running (${(ollamaStatus.models || []).slice(0, 3).join(', ') || 'no models pulled'})`
                  : 'Not Running (127.0.0.1:11434)'}
            </span>
          </div>
          <p className="mt-1 text-[11px] text-[#85867f]">
            Check manually in terminal: <code className="text-[#d1d1ca]">ollama list</code> or <code className="text-[#d1d1ca]">http://127.0.0.1:11434/api/tags</code>
          </p>
          {ollamaStatus?.error && !ollamaStatus?.running && (
            <p className="mt-1 text-[11px] text-amber-300">{ollamaStatus.error}</p>
          )}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={refreshOllamaStatus}
            className="rounded-lg border border-line px-3 py-1.5 text-xs font-medium text-[#d1d1ca] hover:bg-white/[.04]"
          >
            Refresh
          </button>
          {!ollamaStatus?.running && (
            <button
              type="button"
              disabled={startingOllama}
              onClick={handleStartOllama}
              className="rounded-lg bg-lime px-3 py-1.5 text-xs font-semibold text-black hover:bg-lime/90 disabled:opacity-50"
            >
              {startingOllama ? 'Starting...' : 'Start Ollama'}
            </button>
          )}
        </div>
      </div>

      <form onSubmit={handleSave} className="space-y-6 rounded-2xl border border-line bg-[#141512] p-6">
        <div>
          <label className="mb-2 block text-xs font-semibold text-white">Active Provider</label>
          <div className="grid gap-2.5 sm:grid-cols-2">
            {PROVIDERS.map((p) => (
              <button
                key={p.id}
                type="button"
                onClick={() => setForm({ ...form, active_provider: p.id })}
                className={`rounded-xl border p-3 text-left transition ${
                  form.active_provider === p.id
                    ? 'border-lime bg-lime/[.07]'
                    : 'border-line bg-[#171815] hover:border-[#4b4c42]'
                }`}
              >
                <div className="text-xs font-semibold text-white">{p.label}</div>
                <div className="mt-1 text-[11px] text-[#85867f]">{p.hint}</div>
              </button>
            ))}
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">Override Model Name (optional)</span>
            <input
              value={form.model}
              onChange={(e) => setForm({ ...form, model: e.target.value })}
              placeholder="e.g. hermes3:8b, gpt-4o-mini"
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">Hermes Model</span>
            <input
              value={form.hermes_model}
              onChange={(e) => setForm({ ...form, hermes_model: e.target.value })}
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">Ollama Base URL</span>
            <input
              value={form.ollama_base_url}
              onChange={(e) => setForm({ ...form, ollama_base_url: e.target.value })}
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">Hosted Hermes Base URL (optional)</span>
            <input
              value={form.hermes_base_url}
              onChange={(e) => setForm({ ...form, hermes_base_url: e.target.value })}
              placeholder="Leave blank to route Hermes via Ollama"
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">OpenAI-Compatible Base URL</span>
            <input
              value={form.openai_base_url}
              onChange={(e) => setForm({ ...form, openai_base_url: e.target.value })}
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">OpenAI-Compatible Model</span>
            <input
              value={form.openai_model}
              onChange={(e) => setForm({ ...form, openai_model: e.target.value })}
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">OpenAI-Compatible API Key {keyFlags.openai && <span className="text-lime">(configured)</span>}</span>
            <input
              type="password"
              value={form.openai_api_key}
              onChange={(e) => setForm({ ...form, openai_api_key: e.target.value })}
              placeholder="Optional runtime key (never persisted to disk)"
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">GitHub Models Base URL</span>
            <input
              value={form.github_models_base_url}
              onChange={(e) => setForm({ ...form, github_models_base_url: e.target.value })}
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">GitHub Models Model</span>
            <input
              value={form.github_models_model}
              onChange={(e) => setForm({ ...form, github_models_model: e.target.value })}
              placeholder="e.g. openai/gpt-4o, openai/gpt-4o-mini, deepseek/DeepSeek-R1"
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">
              GitHub Models PAT {keyFlags.github_models && <span className="text-lime">(configured)</span>}
            </span>
            <input
              type="password"
              value={form.github_models_api_key}
              onChange={(e) => setForm({ ...form, github_models_api_key: e.target.value })}
              placeholder="GitHub PAT or uses GITHUB_TOKEN / SWE PAT"
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-[#b6b7af]">
              Anthropic API Key (optional) {keyFlags.anthropic && <span className="text-lime">(configured)</span>}
            </span>
            <input
              type="password"
              value={form.anthropic_api_key}
              onChange={(e) => setForm({ ...form, anthropic_api_key: e.target.value })}
              placeholder="Optional runtime key (never persisted to disk)"
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            />
          </label>
        </div>

        <label className="flex items-center gap-2 text-xs text-[#d1d1ca] cursor-pointer">
          <input
            type="checkbox"
            checked={form.allow_cloud_fallback}
            onChange={(e) => setForm({ ...form, allow_cloud_fallback: e.target.checked })}
            className="h-4 w-4 rounded border-line bg-[#1b1c19]"
          />
          <span>Allow cloud fallback (GitHub Models / Anthropic) when local Ollama/vLLM is unreachable</span>
        </label>

        {/* Multi-Model & Multimodal RAG Settings */}
        <div className="border-t border-line pt-5 space-y-4">
          <div className="text-xs font-bold uppercase tracking-[.12em] text-lime">
            Multimodal & Multi-Model RAG Models
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="block">
              <span className="mb-1 block text-xs text-[#b6b7af]">Embedding Provider</span>
              <select
                value={form.rag_embedding_provider}
                onChange={(e) => setForm({ ...form, rag_embedding_provider: e.target.value })}
                className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
              >
                <option value="auto">auto (Remote/Ollama with local dense fallback)</option>
                <option value="local">local (128-dim zero-dependency dense vector)</option>
                <option value="ollama">ollama (Local /v1/embeddings)</option>
                <option value="vllm">vllm (vLLM /v1/embeddings)</option>
                <option value="hermes">hermes (Hermes endpoint /embeddings)</option>
                <option value="openai_compatible">openai_compatible (/v1/embeddings)</option>
              </select>
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-[#b6b7af]">Embedding Model</span>
              <input
                value={form.rag_embedding_model}
                onChange={(e) => setForm({ ...form, rag_embedding_model: e.target.value })}
                placeholder="e.g. nomic-embed-text, text-embedding-3-small"
                className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-[#b6b7af]">Vision-Language Provider (Images/OCR)</span>
              <select
                value={form.rag_vision_provider}
                onChange={(e) => setForm({ ...form, rag_vision_provider: e.target.value })}
                className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
              >
                <option value="auto">auto (Ollama LLaVA / OpenAI Vision fallback)</option>
                <option value="ollama">ollama (Local multimodal vision e.g. llava)</option>
                <option value="openai_compatible">openai_compatible (Vision chat/completions)</option>
                <option value="anthropic">anthropic (Claude multimodal vision)</option>
                <option value="disabled">disabled (Metadata + manual captions only)</option>
              </select>
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-[#b6b7af]">Vision Model</span>
              <input
                value={form.rag_vision_model}
                onChange={(e) => setForm({ ...form, rag_vision_model: e.target.value })}
                placeholder="e.g. llava, qwen2-vl, gpt-4o-mini"
                className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
              />
            </label>
          </div>
          <label className="flex items-center gap-2 text-xs text-[#d1d1ca] cursor-pointer">
            <input
              type="checkbox"
              checked={form.rag_rerank_enabled}
              onChange={(e) => setForm({ ...form, rag_rerank_enabled: e.target.checked })}
              className="h-4 w-4 rounded border-line bg-[#1b1c19]"
            />
            <span>Enable Cross-Model LLM Judge Reranking by default in RAG queries</span>
          </label>
        </div>

        {statusMsg && (
          <div className="flex items-center gap-2 rounded-xl border border-lime/30 bg-lime/[.06] px-4 py-2.5 text-xs text-lime">
            <CheckCircle2 size={14} />
            {statusMsg}
          </div>
        )}

        {testResult && (
          <div
            className={`flex items-start gap-2 rounded-xl border px-4 py-3 text-xs ${
              testResult.connected
                ? 'border-emerald-500/30 bg-emerald-950/20 text-emerald-300'
                : 'border-amber-500/30 bg-amber-950/20 text-amber-200'
            }`}
          >
            {testResult.connected ? <Wifi size={15} className="mt-0.5" /> : <WifiOff size={15} className="mt-0.5" />}
            <div>
              {testResult.connected ? (
                <span>
                  Connected to <strong>{testResult.backend}</strong> ({testResult.model}): "{testResult.reply}"
                </span>
              ) : (
                <span>No live model reachable ({testResult.error}). Deterministic fallback remains active.</span>
              )}
            </div>
          </div>
        )}

        <div className="flex flex-wrap gap-3 border-t border-line pt-4">
          <button
            type="submit"
            disabled={saving}
            className="inline-flex items-center gap-2 rounded-xl bg-lime px-5 py-2.5 text-xs font-bold text-[#141512] hover:brightness-105 disabled:opacity-50"
          >
            <Save size={14} />
            {saving ? 'Saving...' : 'Save Settings'}
          </button>
          <button
            type="button"
            onClick={handleTest}
            disabled={testing}
            className="inline-flex items-center gap-2 rounded-xl border border-line bg-[#1b1c19] px-4 py-2.5 text-xs font-semibold text-white hover:border-lime/40 disabled:opacity-50"
          >
            <RefreshCw size={14} className={testing ? 'animate-spin' : ''} />
            {testing ? 'Probing Provider...' : 'Test Connection'}
          </button>
        </div>
      </form>
    </div>
  )
}
