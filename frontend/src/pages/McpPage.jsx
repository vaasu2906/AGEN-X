import { useEffect, useState } from 'react'
import {
  CheckCircle2,
  Copy,
  Globe,
  Loader2,
  Play,
  Plug,
  Power,
  RefreshCw,
  Server,
  Terminal,
  Trash2,
  Wrench,
} from 'lucide-react'
import api from '../lib/api'

export default function McpPage() {
  const [servers, setServers] = useState([])
  const [tools, setTools] = useState([])
  const [serverInfo, setServerInfo] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [statusMsg, setStatusMsg] = useState('')
  const [copied, setCopied] = useState(false)

  // Add MCP server form
  const [name, setName] = useState('')
  const [transport, setTransport] = useState('stdio')
  const [command, setCommand] = useState('')
  const [argsText, setArgsText] = useState('')
  const [envVarsText, setEnvVarsText] = useState('')
  const [url, setUrl] = useState('')
  const [authEnvVar, setAuthEnvVar] = useState('')
  const [description, setDescription] = useState('')
  const [adding, setAdding] = useState(false)

  // Tool runner state
  const [selectedToolKey, setSelectedToolKey] = useState('')
  const [argsJson, setArgsJson] = useState('{}')
  const [approveGated, setApproveGated] = useState(false)
  const [calling, setCalling] = useState(false)
  const [callOutput, setCallOutput] = useState(null)

  async function loadAll() {
    setLoading(true)
    try {
      const [srvRes, infoRes] = await Promise.all([api.listMcpServers(), api.getMcpServerInfo()])
      const srvList = srvRes.servers || []
      const toolList = srvRes.tools || []
      setServers(srvList)
      setTools(toolList)
      setServerInfo(infoRes)
      if (!selectedToolKey && toolList.length > 0) {
        setSelectedToolKey(toolList[0].qualified_name)
      }
    } catch {
      /* offline */
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadAll()
  }, [])

  async function handleRegisterBuiltin() {
    setError('')
    setStatusMsg('')
    try {
      const res = await api.registerBuiltinMcpServer()
      setStatusMsg(`Registered & probed "${res.server?.name}" (${res.server?.discovered_tools?.length || 0} tools).`)
      await loadAll()
    } catch (err) {
      setError(err?.message || 'Failed to register built-in MCP server.')
    }
  }

  async function handleAddServer(e) {
    e.preventDefault()
    setError('')
    setStatusMsg('')
    setAdding(true)
    try {
      const payload = {
        name: name.trim(),
        transport,
        description: description.trim(),
        ...(transport === 'stdio'
          ? {
              command: command.trim(),
              args: argsText.trim() ? argsText.trim().split(/\s+/) : [],
              env_vars: envVarsText
                .split(',')
                .map((s) => s.trim())
                .filter(Boolean),
            }
          : {
              url: url.trim(),
              header_env_map: authEnvVar.trim() ? { Authorization: authEnvVar.trim() } : {},
            }),
      }
      const res = await api.addMcpServer(payload)
      setStatusMsg(`Added MCP server "${res.server?.name}". Click Discover Tools to probe capabilities.`)
      setName('')
      setCommand('')
      setArgsText('')
      setEnvVarsText('')
      setUrl('')
      setAuthEnvVar('')
      setDescription('')
      await loadAll()
    } catch (err) {
      setError(err?.message || 'Failed to add MCP server.')
    } finally {
      setAdding(false)
    }
  }

  async function handleDiscover(serverId) {
    setError('')
    setStatusMsg('')
    try {
      const res = await api.discoverMcpServer(serverId)
      setStatusMsg(`Discovered ${res.server?.discovered_tools?.length || 0} tool(s) from "${res.server?.name}".`)
      await loadAll()
    } catch (err) {
      setError(err?.message || 'Discovery handshake failed.')
      await loadAll()
    }
  }

  async function handleToggle(srv) {
    try {
      await api.patchMcpServer(srv.server_id, { enabled: !srv.enabled })
      await loadAll()
    } catch (err) {
      setError(err?.message || 'Toggle failed.')
    }
  }

  async function handleDelete(serverId) {
    try {
      await api.deleteMcpServer(serverId)
      await loadAll()
    } catch (err) {
      setError(err?.message || 'Delete failed.')
    }
  }

  async function handleCallTool(e) {
    e.preventDefault()
    const match = tools.find((t) => t.qualified_name === selectedToolKey)
    if (!match) return
    setCalling(true)
    setError('')
    setCallOutput(null)
    try {
      const parsedArgs = argsJson.trim() ? JSON.parse(argsJson) : {}
      const res = await api.callMcpTool(match.server_id, match.name, parsedArgs, approveGated)
      setCallOutput(res)
    } catch (err) {
      setError(err?.message || 'MCP tool call failed.')
    } finally {
      setCalling(false)
    }
  }

  function copySnippet() {
    if (!serverInfo?.stdio_config) return
    navigator.clipboard?.writeText(JSON.stringify(serverInfo.stdio_config, null, 2))
    setCopied(true)
    setTimeout(() => setCopied(false), 1800)
  }

  return (
    <div className="mx-auto max-w-[1360px] px-5 pb-16 pt-8 sm:px-8">
      <div className="mb-8 flex flex-col justify-between gap-4 lg:flex-row lg:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2 text-[10px] font-bold tracking-[.16em] text-lime">
            <Plug size={13} />MODEL CONTEXT PROTOCOL (MCP)
          </div>
          <h1 className="font-display text-3xl font-semibold tracking-tight text-[#eee]">
            MCP Client & Server Hub
          </h1>
          <p className="mt-2 max-w-2xl text-sm leading-6 text-[#85867f]">
            Connect external MCP servers (stdio or HTTP/SSE) to expand AGEN-X agents with dynamic tools & resources, or connect external clients (Claude Desktop, Cursor, Antigravity IDE) to AGEN-X's own MCP Server.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            onClick={handleRegisterBuiltin}
            className="inline-flex items-center gap-2 rounded-xl bg-lime px-4 py-2 text-xs font-bold text-[#141512] hover:brightness-105"
          >
            <Server size={14} />
            Enable Built-in AGEN-X MCP Server
          </button>
          <button
            onClick={loadAll}
            className="inline-flex items-center gap-1.5 rounded-xl border border-line bg-[#171815] px-3 py-2 text-xs text-[#ccc] hover:border-lime/40"
          >
            <RefreshCw size={13} className={loading ? 'animate-spin text-lime' : ''} />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="mb-5 rounded-xl border border-red-500/40 bg-red-950/25 px-4 py-3 text-xs text-red-200">
          {error}
        </div>
      )}
      {statusMsg && (
        <div className="mb-5 rounded-xl border border-lime/30 bg-lime/[.07] px-4 py-3 text-xs text-lime">
          {statusMsg}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-12">
        {/* Left: Connected Servers + Add Form */}
        <section className="space-y-6 lg:col-span-7">
          {/* Configured Servers */}
          <div className="rounded-2xl border border-line bg-[#141512] p-5">
            <div className="mb-4 flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-sm font-bold text-white">
                <Server size={15} className="text-lime" />
                Configured MCP Servers ({servers.length})
              </h2>
              <span className="font-mono text-[10px] text-[#85867f]">{tools.length} discovered tool(s)</span>
            </div>

            {servers.length === 0 ? (
              <p className="py-8 text-center text-xs text-[#6f7069]">
                No MCP servers registered yet. Click "Enable Built-in AGEN-X MCP Server" above or add a stdio/HTTP server below.
              </p>
            ) : (
              <div className="space-y-3">
                {servers.map((srv) => (
                  <div key={srv.server_id} className="rounded-xl border border-line bg-[#171815] p-4">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="text-sm font-semibold text-white">{srv.name}</span>
                          <span className="rounded-full border border-line bg-[#1e201b] px-2 py-0.5 font-mono text-[10px] text-lime">
                            {srv.transport}
                          </span>
                          <span
                            className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                              srv.enabled ? 'bg-emerald-500/15 text-emerald-300' : 'bg-zinc-700/40 text-zinc-400'
                            }`}
                          >
                            {srv.enabled ? 'Enabled' : 'Disabled'}
                          </span>
                        </div>
                        <p className="mt-1 font-mono text-[11px] text-[#8f9088]">
                          {srv.transport === 'stdio' ? `${srv.command} ${(srv.args || []).join(' ')}` : srv.url}
                        </p>
                        {srv.description && <p className="mt-1 text-xs text-[#b5b6ad]">{srv.description}</p>}
                      </div>

                      <div className="flex items-center gap-1.5">
                        <button
                          onClick={() => handleDiscover(srv.server_id)}
                          className="inline-flex items-center gap-1 rounded-lg border border-lime/30 bg-lime/10 px-2.5 py-1.5 text-[11px] font-semibold text-lime hover:bg-lime/20"
                        >
                          <RefreshCw size={11} /> Discover Tools
                        </button>
                        <button
                          onClick={() => handleToggle(srv)}
                          title={srv.enabled ? 'Disable' : 'Enable'}
                          className="rounded-lg border border-line p-1.5 text-[#aaa] hover:text-white"
                        >
                          <Power size={13} />
                        </button>
                        <button
                          onClick={() => handleDelete(srv.server_id)}
                          title="Delete"
                          className="rounded-lg border border-line p-1.5 text-[#aaa] hover:text-red-300"
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>
                    </div>

                    {srv.last_error && (
                      <div className="mt-2 rounded-lg border border-red-500/30 bg-red-950/20 px-3 py-1.5 text-[11px] text-red-300">
                        {srv.last_error}
                      </div>
                    )}

                    {srv.discovered_tools?.length > 0 && (
                      <div className="mt-3 flex flex-wrap gap-1.5">
                        {srv.discovered_tools.map((t) => (
                          <button
                            key={t.name}
                            type="button"
                            onClick={() => setSelectedToolKey(`mcp:${srv.server_id}:${t.name}`)}
                            className="rounded-md border border-line bg-[#11120f] px-2 py-1 font-mono text-[10px] text-[#d6d6cf] hover:border-lime/40 hover:text-lime"
                          >
                            {t.name}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Add Server Form */}
          <form onSubmit={handleAddServer} className="rounded-2xl border border-line bg-[#141512] p-5 space-y-4">
            <h2 className="text-sm font-bold text-white">Connect New MCP Server</h2>
            <div className="grid gap-3 sm:grid-cols-2">
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Server name (e.g. Filesystem MCP)"
                className="rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
              />
              <select
                value={transport}
                onChange={(e) => setTransport(e.target.value)}
                className="rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
              >
                <option value="stdio">stdio (Local Subprocess)</option>
                <option value="http">http (Streamable HTTP / SSE JSON-RPC)</option>
              </select>
            </div>

            {transport === 'stdio' ? (
              <div className="grid gap-3 sm:grid-cols-3">
                <input
                  required
                  value={command}
                  onChange={(e) => setCommand(e.target.value)}
                  placeholder="Executable (e.g. npx, python, uvx)"
                  className="rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
                />
                <input
                  value={argsText}
                  onChange={(e) => setArgsText(e.target.value)}
                  placeholder="Args space-separated"
                  className="rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
                />
                <input
                  value={envVarsText}
                  onChange={(e) => setEnvVarsText(e.target.value)}
                  placeholder="Env var names (e.g. GITHUB_TOKEN)"
                  className="rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
                />
              </div>
            ) : (
              <div className="grid gap-3 sm:grid-cols-2">
                <input
                  required
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  placeholder="Enter MCP server HTTP URL"
                  className="rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
                />
                <input
                  value={authEnvVar}
                  onChange={(e) => setAuthEnvVar(e.target.value)}
                  placeholder="Auth Header Env Var (e.g. MCP_BEARER_TOKEN)"
                  className="rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
                />
              </div>
            )}

            <div className="flex flex-wrap gap-3">
              <input
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="Optional description"
                className="flex-1 rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
              />
              <button
                type="submit"
                disabled={adding}
                className="inline-flex items-center gap-2 rounded-xl bg-lime px-4 py-2 text-xs font-bold text-[#141512] hover:brightness-105 disabled:opacity-50"
              >
                {adding ? <Loader2 size={14} className="animate-spin" /> : <Plug size={14} />}
                Add MCP Server
              </button>
            </div>
          </form>
        </section>

        {/* Right: Interactive MCP Tool Runner + Expose AGEN-X MCP Server */}
        <section className="space-y-6 lg:col-span-5">
          <form onSubmit={handleCallTool} className="rounded-2xl border border-line bg-[#141512] p-5 space-y-3.5">
            <h2 className="flex items-center gap-2 text-sm font-bold text-white">
              <Wrench size={15} className="text-lime" />
              Interactive MCP Tool Runner
            </h2>
            <select
              value={selectedToolKey}
              onChange={(e) => setSelectedToolKey(e.target.value)}
              className="w-full rounded-xl border border-line bg-[#1b1c19] px-3 py-2 text-xs text-white outline-none focus:border-lime"
            >
              <option value="">-- Select a discovered MCP tool --</option>
              {tools.map((t) => (
                <option key={t.qualified_name} value={t.qualified_name}>
                  {t.server_name} :: {t.name}
                </option>
              ))}
            </select>

            <textarea
              rows={4}
              value={argsJson}
              onChange={(e) => setArgsJson(e.target.value)}
              placeholder='{"operation": "stats"}'
              className="w-full rounded-xl border border-line bg-[#0f100e] p-3 font-mono text-xs text-[#d6d6cf] outline-none focus:border-lime"
            />

            <label className="flex cursor-pointer items-center gap-2 text-[11px] text-[#c7c7bf]">
              <input
                type="checkbox"
                checked={approveGated}
                onChange={(e) => setApproveGated(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-line bg-[#1b1c19]"
              />
              Confirm permission-gated actions (delete / email / push)
            </label>

            <button
              type="submit"
              disabled={calling || !selectedToolKey}
              className="flex w-full items-center justify-center gap-2 rounded-xl bg-lime px-4 py-2.5 text-xs font-bold text-[#141512] hover:brightness-105 disabled:opacity-50"
            >
              {calling ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
              Invoke MCP Tool
            </button>

            {callOutput && (
              <pre className="max-h-60 overflow-auto rounded-xl border border-line bg-[#0d0e0c] p-3 font-mono text-[11px] text-[#e1e1da]">
                {JSON.stringify(callOutput, null, 2)}
              </pre>
            )}
          </form>

          {/* AGEN-X MCP Server Info */}
          <div className="rounded-2xl border border-line bg-[#141512] p-5 space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-sm font-bold text-white">
                <Terminal size={15} className="text-lime" />
                AGEN-X as an MCP Server
              </h2>
              <button
                type="button"
                onClick={copySnippet}
                className="inline-flex items-center gap-1 rounded-lg border border-line px-2.5 py-1 text-[11px] text-[#ccc] hover:border-lime/40"
              >
                {copied ? <CheckCircle2 size={12} className="text-lime" /> : <Copy size={12} />}
                {copied ? 'Copied' : 'Copy Config'}
              </button>
            </div>
            <p className="text-xs text-[#8f9088]">
              Connect Antigravity, Cursor, or Claude Desktop to AGEN-X ({serverInfo?.exposed_tools?.length || 0} tools,{' '}
              {serverInfo?.exposed_resources?.length || 0} resources):
            </p>
            <div className="flex items-center gap-2 rounded-lg border border-line bg-[#171815] px-3 py-2 text-[11px] text-[#cfcfc7]">
              <Globe size={13} className="shrink-0 text-lime" />
              <span className="truncate font-mono">{serverInfo?.http_endpoint || 'POST /mcp'}</span>
            </div>
            <pre className="max-h-52 overflow-auto rounded-xl border border-line bg-[#0d0e0c] p-3 font-mono text-[10px] text-[#b8b9b0]">
              {JSON.stringify(serverInfo?.stdio_config || {}, null, 2)}
            </pre>
          </div>
        </section>
      </div>
    </div>
  )
}
