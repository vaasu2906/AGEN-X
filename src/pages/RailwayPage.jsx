import { useEffect, useState } from 'react'
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  CreditCard,
  ExternalLink,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Ticket,
  TrainFront,
  Trash2,
  UserCheck,
  Wallet,
  XCircle,
} from 'lucide-react'
import api from '../lib/api'

const EXAMPLE_COMMANDS = [
  'Book my ticket tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad',
  'Book tomorrow Tatkal sharp 11 AM from New Delhi to Lucknow with wallet auto-debit max budget 1200',
]

const STATUS_BADGE = {
  SCHEDULED: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
  AWAITING_DETAILS: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  PRE_WARMED: 'bg-indigo-500/15 text-indigo-300 border-indigo-500/30',
  CAPTCHA_HANDOFF: 'bg-orange-500/15 text-orange-300 border-orange-500/30',
  LIVE_CHECKOUT_HANDOFF: 'bg-purple-500/15 text-purple-300 border-purple-500/30',
  PAYMENT_PENDING: 'bg-yellow-500/15 text-yellow-300 border-yellow-500/30',
  CONFIRMED: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  FAILED: 'bg-red-500/15 text-red-300 border-red-500/30',
  CANCELLED: 'bg-zinc-600/20 text-zinc-400 border-zinc-600/30',
}

export default function RailwayPage() {
  const [command, setCommand] = useState('')
  const [bookings, setBookings] = useState([])
  const [activeId, setActiveId] = useState(null)
  const [vault, setVault] = useState({
    wallet_balance: 5000,
    max_budget_limit: 2000,
    auto_debit: false,
    default_payment_mode: 'UPI_APPROVAL',
    contact_phone: '',
    destination_address: '',
    passengers: [],
  })
  const [newPax, setNewPax] = useState({
    name: '',
    age: '',
    gender: 'M',
    berth_preference: 'LB',
  })
  const [missingForm, setMissingForm] = useState({
    travel_class: '3A',
    journey_date: '',
    pax_name: '',
    pax_age: '',
    pax_gender: 'M',
  })
  const [surgeTest, setSurgeTest] = useState(false)
  const [emailReceipt, setEmailReceipt] = useState(false)
  const [execMode, setExecMode] = useState('assisted_live')
  const [realPnrForm, setRealPnrForm] = useState({ pnr: '', train_no: '', exact_fare: '', berth_status: 'CNF' })
  const [copiedKey, setCopiedKey] = useState('')
  const [nowTs, setNowTs] = useState(() => Date.now() / 1000)
  const [busy, setBusy] = useState(false)
  const [savingVault, setSavingVault] = useState(false)
  const [error, setError] = useState('')
  const [statusMsg, setStatusMsg] = useState('')

  async function loadAll() {
    try {
      const [bRes, vRes] = await Promise.all([api.listRailwayBookings(), api.getRailwayVault()])
      const list = bRes.bookings || []
      setBookings(list)
      if (!activeId && list.length > 0) {
        setActiveId(list[0].booking_id)
      }
      if (vRes.vault) {
        setVault(vRes.vault)
      }
    } catch {
      /* offline */
    }
  }

  useEffect(() => {
    loadAll()
  }, [])

  // Live 1s countdown clock for 90-second HITL payment confirmation
  useEffect(() => {
    const id = setInterval(() => setNowTs(Date.now() / 1000), 1000)
    return () => clearInterval(id)
  }, [])

  const activeBooking = bookings.find((b) => b.booking_id === activeId) || bookings[0] || null

  function upsertBooking(updated) {
    setBookings((prev) => [updated, ...prev.filter((b) => b.booking_id !== updated.booking_id)])
    setActiveId(updated.booking_id)
  }

  async function handlePlan(e) {
    e?.preventDefault()
    if (!command.trim() || busy) return
    setBusy(true)
    setError('')
    setStatusMsg('')
    try {
      const res = await api.createRailwayBooking({
        command: command.trim(),
        execution_mode: execMode,
      })
      upsertBooking(res.booking)
      setCommand('')
      setStatusMsg(
        res.booking.status === 'SCHEDULED'
          ? `Scheduled Tatkal job ${res.booking.booking_id} for ${res.booking.window_info?.execution_label}.`
          : `Parsed booking ${res.booking.booking_id} — missing mandatory details before locking schedule.`
      )
    } catch (err) {
      setError(err?.message || 'Unable to plan Tatkal booking.')
    } finally {
      setBusy(false)
    }
  }

  async function handleCompleteDetails(e) {
    e.preventDefault()
    if (!activeBooking || busy) return
    setBusy(true)
    setError('')
    try {
      const patch = {}
      if (activeBooking.missing_fields?.includes('travel_class')) {
        patch.travel_class = missingForm.travel_class
      }
      if (activeBooking.missing_fields?.includes('journey_date') && missingForm.journey_date) {
        patch.journey_date = missingForm.journey_date
      }
      if (
        activeBooking.missing_fields?.some((m) => m.includes('passenger')) &&
        missingForm.pax_name.trim()
      ) {
        patch.passengers = [
          {
            name: missingForm.pax_name.trim(),
            age: Number(missingForm.pax_age) || 28,
            gender: missingForm.pax_gender || 'M',
            berth_preference: 'LB',
          },
        ]
      }
      const res = await api.completeRailwayDetails(activeBooking.booking_id, patch)
      upsertBooking(res.booking)
    } catch (err) {
      setError(err?.message || 'Could not complete missing booking details.')
    } finally {
      setBusy(false)
    }
  }

  async function runStep(fn) {
    setBusy(true)
    setError('')
    try {
      const res = await fn()
      upsertBooking(res.booking)
      await loadAll()
    } catch (err) {
      setError(err?.message || 'Action failed.')
    } finally {
      setBusy(false)
    }
  }

  async function saveVault(nextVault = vault) {
    setSavingVault(true)
    setError('')
    try {
      const res = await api.updateRailwayVault(nextVault)
      setVault(res.vault)
      setStatusMsg('Railway Passenger & Wallet Vault saved.')
    } catch (err) {
      setError(err?.message || 'Failed to save vault.')
    } finally {
      setSavingVault(false)
    }
  }

  async function addVaultPassenger() {
    if (!newPax.name.trim() || !newPax.age) return
    const next = {
      ...vault,
      passengers: [
        ...(vault.passengers || []),
        {
          name: newPax.name.trim(),
          age: Number(newPax.age),
          gender: newPax.gender,
          berth_preference: newPax.berth_preference,
        },
      ],
    }
    setNewPax({ name: '', age: '', gender: 'M', berth_preference: 'LB' })
    await saveVault(next)
  }

  async function removeVaultPassenger(idx) {
    const next = {
      ...vault,
      passengers: (vault.passengers || []).filter((_, i) => i !== idx),
    }
    await saveVault(next)
  }

  const payReq = activeBooking?.payment_request
  const remainingSec =
    payReq?.expires_at_ts && activeBooking?.status === 'PAYMENT_PENDING'
      ? Math.max(0, Math.floor(payReq.expires_at_ts - nowTs))
      : null

  return (
    <div className="mx-auto max-w-[1380px] px-5 pb-16 pt-8 sm:px-8">
      <div className="mb-8 flex flex-col justify-between gap-4 lg:flex-row lg:items-end">
        <div>
          <div className="mb-2 flex items-center gap-2 text-[10px] font-bold tracking-[.16em] text-lime">
            <TrainFront size={13} />DOTS RAILWAY BOOKING AGENT
          </div>
          <h1 className="font-display text-3xl font-semibold tracking-tight text-[#eee]">
            Governed Tatkal Booking Console
          </h1>
          <p className="mt-2 max-w-2xl text-sm leading-6 text-[#85867f]">
            Planner → Scheduler & Pre-Warm → Executor → Critic Payment Governance. Runs against the sandboxed IRCTC simulator with human-only CAPTCHA handoff pause, fallback routing on REGRET/TQWL&gt;10, and Mode A/Mode B payment caps.
          </p>
        </div>
        <div className="flex items-center gap-2 rounded-xl border border-line bg-[#171815] px-4 py-2 text-xs text-[#cfcfc7]">
          <Wallet size={14} className="text-lime" />
          <span>Vault Balance:</span>
          <strong className="text-white">₹{Number(vault.wallet_balance || 0).toFixed(0)}</strong>
        </div>
      </div>

      {/* NLP Booking Command Bar */}
      <form onSubmit={handlePlan} className="mb-6 rounded-2xl border border-line bg-[#141512] p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label className="block text-xs font-semibold text-white">
            Natural-Language Tatkal Booking Command
          </label>
          <select
            value={execMode}
            onChange={(e) => setExecMode(e.target.value)}
            className="rounded-lg border border-line bg-[#191a17] px-3 py-1.5 text-[11px] font-medium text-lime outline-none"
          >
            <option value="assisted_live">Mode: Assisted Live IRCTC (Official Portal + PNR Tracker)</option>
            <option value="sandbox_sim">Mode: Local Sandbox Simulator (Safe Offline Testing)</option>
          </select>
        </div>
        <div className="flex flex-col gap-2 sm:flex-row">
          <input
            value={command}
            onChange={(e) => setCommand(e.target.value)}
            placeholder="e.g. Book my ticket tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad"
            className="flex-1 rounded-xl border border-line bg-[#191a17] px-4 py-2.5 text-xs text-white outline-none focus:border-lime"
          />
          <button
            type="submit"
            disabled={busy || !command.trim()}
            className="inline-flex items-center justify-center gap-2 rounded-xl bg-lime px-5 py-2.5 text-xs font-bold text-[#141512] hover:brightness-105 disabled:opacity-50"
          >
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
            Parse & Schedule
          </button>
        </div>
        <div className="flex flex-wrap gap-2">
          {EXAMPLE_COMMANDS.map((ex) => (
            <button
              key={ex}
              type="button"
              onClick={() => setCommand(ex)}
              className="rounded-full border border-line bg-[#171815] px-3 py-1 text-[11px] text-[#b4b5ac] hover:border-lime/40 hover:text-white"
            >
              {ex}
            </button>
          ))}
        </div>
      </form>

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
        {/* Left: Vault & Scheduled Queue */}
        <aside className="space-y-6 lg:col-span-4">
          {/* Passenger & Wallet Vault */}
          <div className="rounded-2xl border border-line bg-[#141512] p-5 space-y-4">
            <h2 className="flex items-center gap-2 text-sm font-bold text-white">
              <UserCheck size={15} className="text-lime" />
              Passenger & Payment Vault
            </h2>

            {vault.passengers?.length === 0 ? (
              <p className="text-xs text-[#787971]">No saved passengers yet. Add at least one passenger before scheduling Tatkal bookings.</p>
            ) : (
              <div className="space-y-2">
                {vault.passengers.map((p, idx) => (
                  <div
                    key={idx}
                    className="flex items-center justify-between rounded-xl border border-line bg-[#171815] px-3 py-2 text-xs"
                  >
                    <div>
                      <div className="font-semibold text-white">{p.name}</div>
                      <div className="text-[11px] text-[#8d8e86]">
                        {p.age} yrs · {p.gender} · Berth {p.berth_preference}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => removeVaultPassenger(idx)}
                      className="rounded p-1 text-[#8d8e86] hover:text-red-300"
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                ))}
              </div>
            )}

            <div className="grid grid-cols-2 gap-2">
              <input
                value={newPax.name}
                onChange={(e) => setNewPax({ ...newPax, name: e.target.value })}
                placeholder="Passenger name"
                className="col-span-2 rounded-lg border border-line bg-[#1b1c19] px-3 py-1.5 text-xs text-white outline-none focus:border-lime"
              />
              <input
                type="number"
                value={newPax.age}
                onChange={(e) => setNewPax({ ...newPax, age: e.target.value })}
                placeholder="Age"
                className="rounded-lg border border-line bg-[#1b1c19] px-3 py-1.5 text-xs text-white outline-none focus:border-lime"
              />
              <select
                value={newPax.gender}
                onChange={(e) => setNewPax({ ...newPax, gender: e.target.value })}
                className="rounded-lg border border-line bg-[#1b1c19] px-2.5 py-1.5 text-xs text-white outline-none"
              >
                <option value="M">Male (M)</option>
                <option value="F">Female (F)</option>
                <option value="O">Other (O)</option>
              </select>
              <select
                value={newPax.berth_preference}
                onChange={(e) => setNewPax({ ...newPax, berth_preference: e.target.value })}
                className="rounded-lg border border-line bg-[#1b1c19] px-2.5 py-1.5 text-xs text-white outline-none"
              >
                <option value="LB">Lower Berth (LB)</option>
                <option value="MB">Middle Berth (MB)</option>
                <option value="UB">Upper Berth (UB)</option>
                <option value="SL">Side Lower (SL)</option>
                <option value="WS">Window Seat (WS)</option>
              </select>
              <button
                type="button"
                onClick={addVaultPassenger}
                disabled={savingVault || !newPax.name.trim() || !newPax.age}
                className="inline-flex items-center justify-center gap-1 rounded-lg border border-lime/40 bg-lime/15 px-3 py-1.5 text-xs font-semibold text-lime hover:bg-lime/25 disabled:opacity-40"
              >
                <Plus size={12} /> Add Pax
              </button>
            </div>

            <div className="space-y-2.5 border-t border-line pt-3 text-xs">
              <div className="grid grid-cols-2 gap-2">
                <label className="block">
                  <span className="mb-1 block text-[11px] text-[#8d8e86]">Wallet Balance (₹)</span>
                  <input
                    type="number"
                    value={vault.wallet_balance}
                    onChange={(e) => setVault({ ...vault, wallet_balance: Number(e.target.value) })}
                    className="w-full rounded-lg border border-line bg-[#1b1c19] px-2.5 py-1.5 text-xs text-white"
                  />
                </label>
                <label className="block">
                  <span className="mb-1 block text-[11px] text-[#8d8e86]">Auto-Debit Cap (₹)</span>
                  <input
                    type="number"
                    value={vault.max_budget_limit}
                    onChange={(e) => setVault({ ...vault, max_budget_limit: Number(e.target.value) })}
                    className="w-full rounded-lg border border-line bg-[#1b1c19] px-2.5 py-1.5 text-xs text-white"
                  />
                </label>
              </div>
              <label className="flex cursor-pointer items-center gap-2 text-[11px] text-[#d1d1ca]">
                <input
                  type="checkbox"
                  checked={Boolean(vault.auto_debit)}
                  onChange={(e) =>
                    setVault({
                      ...vault,
                      auto_debit: e.target.checked,
                      default_payment_mode: e.target.checked ? 'WALLET_AUTO_DEBIT' : 'UPI_APPROVAL',
                    })
                  }
                  className="h-3.5 w-3.5 rounded border-line bg-[#1b1c19]"
                />
                Enable Mode B Wallet Auto-Debit (aborts above cap)
              </label>
              <button
                type="button"
                onClick={() => saveVault(vault)}
                disabled={savingVault}
                className="w-full rounded-lg border border-line bg-[#1b1c19] py-2 text-xs font-semibold text-white hover:border-lime/40"
              >
                {savingVault ? 'Saving Vault...' : 'Save Wallet & Budget Settings'}
              </button>
            </div>
          </div>

          {/* Bookings List */}
          <div className="rounded-2xl border border-line bg-[#141512] p-5">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-bold text-white">Scheduled & Recent Jobs</h2>
              <button onClick={loadAll} className="text-[#999] hover:text-lime">
                <RefreshCw size={13} />
              </button>
            </div>
            {bookings.length === 0 ? (
              <p className="py-6 text-center text-xs text-[#6f7069]">No railway jobs yet.</p>
            ) : (
              <div className="max-h-[300px] space-y-2 overflow-y-auto pr-1">
                {bookings.map((b) => (
                  <button
                    key={b.booking_id}
                    onClick={() => setActiveId(b.booking_id)}
                    className={`w-full rounded-xl border p-3 text-left transition ${
                      activeBooking?.booking_id === b.booking_id
                        ? 'border-lime/40 bg-white/[.04]'
                        : 'border-line bg-[#171815] hover:border-[#4b4c42]'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-semibold text-white">
                        {b.origin_code || '?'} → {b.destination_code || '?'}
                      </span>
                      <span
                        className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                          STATUS_BADGE[b.status] || STATUS_BADGE.SCHEDULED
                        }`}
                      >
                        {b.status}
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] text-[#8d8e86]">
                      {b.journey_date || 'Date TBD'} · {b.travel_class || 'Class TBD'} · {b.quota}
                    </div>
                  </button>
                ))}
              </div>
            )}
          </div>
        </aside>

        {/* Right: Active Workflow Detail (Planner Summary -> Executor -> Human CAPTCHA -> Critic Payment) */}
        <section className="space-y-5 lg:col-span-8">
          {!activeBooking ? (
            <div className="flex h-full min-h-[360px] flex-col items-center justify-center rounded-2xl border border-line bg-[#141512] p-8 text-center">
              <TrainFront size={36} className="mb-3 text-lime/60" />
              <h2 className="text-base font-semibold text-white">No Booking Selected</h2>
              <p className="mt-1 max-w-md text-xs text-[#85867f]">
                Add passenger profile details in the Vault, then enter a Tatkal command above (e.g., &quot;Book my ticket tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad&quot;).
              </p>
            </div>
          ) : (
            <div className="space-y-5 rounded-2xl border border-line bg-[#141512] p-6">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-4">
                <div>
                  <span className="font-mono text-[11px] text-lime">{activeBooking.booking_id}</span>
                  <h2 className="text-lg font-bold text-white">
                    {activeBooking.origin_name || 'Origin'} ({activeBooking.origin_code || '?'}) →{' '}
                    {activeBooking.destination_name || 'Destination'} ({activeBooking.destination_code || '?'})
                  </h2>
                </div>
                <span
                  className={`rounded-full border px-3 py-1 text-xs font-bold ${
                    STATUS_BADGE[activeBooking.status] || STATUS_BADGE.SCHEDULED
                  }`}
                >
                  {activeBooking.status}
                </span>
              </div>

              {/* Structured Confirmation Summary */}
              <div className="rounded-xl border border-line bg-[#171815] p-4">
                <div className="mb-2 text-[10px] font-bold uppercase tracking-[.14em] text-lime">
                  Scheduled Job Summary
                </div>
                <pre className="whitespace-pre-wrap font-sans text-xs leading-6 text-[#e4e4dc]">
                  {activeBooking.confirmation_summary}
                </pre>
              </div>

              {/* Missing Mandatory Fields Card */}
              {activeBooking.status === 'AWAITING_DETAILS' && (
                <form
                  onSubmit={handleCompleteDetails}
                  className="rounded-xl border-2 border-amber-400/35 bg-[#1b1a12] p-4 space-y-3"
                >
                  <div className="flex items-center gap-2 text-xs font-bold text-amber-300">
                    <AlertTriangle size={15} />
                    Missing Mandatory Fields: {(activeBooking.missing_fields || []).join(', ')}
                  </div>
                  <div className="grid gap-3 sm:grid-cols-3">
                    {activeBooking.missing_fields?.includes('travel_class') && (
                      <select
                        value={missingForm.travel_class}
                        onChange={(e) => setMissingForm({ ...missingForm, travel_class: e.target.value })}
                        className="rounded-lg border border-line bg-[#141512] px-3 py-2 text-xs text-white"
                      >
                        <option value="3A">3A (AC 3 Tier - 10 AM)</option>
                        <option value="2A">2A (AC 2 Tier - 10 AM)</option>
                        <option value="CC">CC (Chair Car - 10 AM)</option>
                        <option value="SL">SL (Sleeper - 11 AM)</option>
                      </select>
                    )}
                    {activeBooking.missing_fields?.some((m) => m.includes('passenger')) && (
                      <>
                        <input
                          required
                          placeholder="Passenger Full Name"
                          value={missingForm.pax_name}
                          onChange={(e) => setMissingForm({ ...missingForm, pax_name: e.target.value })}
                          className="rounded-lg border border-line bg-[#141512] px-3 py-2 text-xs text-white"
                        />
                        <input
                          required
                          type="number"
                          placeholder="Age"
                          value={missingForm.pax_age}
                          onChange={(e) => setMissingForm({ ...missingForm, pax_age: e.target.value })}
                          className="rounded-lg border border-line bg-[#141512] px-3 py-2 text-xs text-white"
                        />
                      </>
                    )}
                  </div>
                  <button
                    type="submit"
                    disabled={busy}
                    className="rounded-lg bg-lime px-4 py-2 text-xs font-bold text-[#141512]"
                  >
                    Lock Tatkal Window
                  </button>
                </form>
              )}

              {/* Execution Step Controls */}
              {['SCHEDULED', 'PRE_WARMED'].includes(activeBooking.status) && (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-[#171815] p-4">
                  <div className="flex flex-wrap items-center gap-2.5">
                    {activeBooking.status === 'SCHEDULED' && (
                      <button
                        onClick={() => runStep(() => api.preWarmRailwayBooking(activeBooking.booking_id))}
                        disabled={busy}
                        className="inline-flex items-center gap-1.5 rounded-xl border border-lime/40 bg-lime/15 px-4 py-2 text-xs font-semibold text-lime hover:bg-lime/25"
                      >
                        <Clock size={14} /> Run T-15m Pre-Warm
                      </button>
                    )}
                    <button
                      onClick={() => runStep(() => api.prepareLiveIrctcHandoff(activeBooking.booking_id))}
                      disabled={busy}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-lime px-4 py-2 text-xs font-bold text-[#141512] hover:brightness-105"
                    >
                      <ExternalLink size={14} /> Open Official IRCTC Assisted Checkout
                    </button>
                    <button
                      onClick={() =>
                        runStep(() =>
                          api.executeRailwayBooking(activeBooking.booking_id, surgeTest ? 2.5 : 1.0)
                        )
                      }
                      disabled={busy}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-line bg-[#1b1c19] px-3.5 py-2 text-xs font-semibold text-[#e1e1da] hover:border-lime/40"
                    >
                      <Play size={13} /> Run Sandbox Simulator
                    </button>
                  </div>
                  <label className="flex cursor-pointer items-center gap-2 text-[11px] text-[#b6b7af]">
                    <input
                      type="checkbox"
                      checked={surgeTest}
                      onChange={(e) => setSurgeTest(e.target.checked)}
                      className="h-3.5 w-3.5 rounded border-line bg-[#1b1c19]"
                    />
                    Simulate 2.5x Surge (Simulator)
                  </label>
                </div>
              )}

              {/* Assisted Live Official IRCTC Checkout Card */}
              {activeBooking.assisted_handoff &&
                ['SCHEDULED', 'PRE_WARMED', 'LIVE_CHECKOUT_HANDOFF'].includes(activeBooking.status) && (
                  <div className="rounded-xl border-2 border-purple-400/35 bg-[#17141d] p-5 space-y-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <h3 className="text-sm font-bold text-purple-200">
                          Official IRCTC Live Checkout Handoff (Real Ticket)
                        </h3>
                        <p className="mt-1 text-xs text-[#cec8da]">
                          {activeBooking.assisted_handoff.compliance_note}
                        </p>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <a
                          href={activeBooking.assisted_handoff.irctc_portal_url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1.5 rounded-xl bg-lime px-4 py-2 text-xs font-bold text-[#141512] hover:brightness-105"
                        >
                          <ExternalLink size={14} /> Launch irctc.co.in
                        </a>
                        <button
                          type="button"
                          onClick={() => {
                            navigator.clipboard?.writeText(activeBooking.assisted_handoff.copy_block || '')
                            setCopiedKey('manifest')
                            setTimeout(() => setCopiedKey(''), 1800)
                          }}
                          className="inline-flex items-center gap-1.5 rounded-xl border border-line bg-[#1f1c26] px-3 py-2 text-xs text-white hover:border-lime/40"
                        >
                          {copiedKey === 'manifest' ? <CheckCircle2 size={13} className="text-lime" /> : <Copy size={13} />}
                          {copiedKey === 'manifest' ? 'Copied Manifest' : 'Copy Full Manifest'}
                        </button>
                      </div>
                    </div>

                    {/* Quick Copy Pills for Rapid Tatkal Form Entry */}
                    <div className="flex flex-wrap gap-2">
                      {[
                        { label: 'Origin', val: activeBooking.origin_code },
                        { label: 'Dest', val: activeBooking.destination_code },
                        { label: 'Date', val: activeBooking.journey_date },
                        { label: 'Class', val: activeBooking.travel_class },
                        ...(activeBooking.passengers || []).map((p, i) => ({
                          label: `Pax ${i + 1}`,
                          val: `${p.name} (${p.age} ${p.gender})`,
                        })),
                      ].map((item, i) => (
                        <button
                          key={i}
                          type="button"
                          onClick={() => {
                            navigator.clipboard?.writeText(String(item.val || ''))
                            setCopiedKey(`pill_${i}`)
                            setTimeout(() => setCopiedKey(''), 1200)
                          }}
                          className="inline-flex items-center gap-1 rounded-lg border border-line bg-[#11120f] px-2.5 py-1 text-[11px] text-[#e1e1da] hover:border-lime/40"
                        >
                          <span className="text-[#888]">{item.label}:</span>
                          <strong>{item.val}</strong>
                          <Copy size={10} className="text-lime" />
                        </button>
                      ))}
                    </div>

                    {/* Record Real PNR After Official IRCTC Payment */}
                    <form
                      onSubmit={(e) => {
                        e.preventDefault()
                        runStep(() =>
                          api.confirmRealIrctcPnr(activeBooking.booking_id, {
                            pnr: realPnrForm.pnr,
                            train_no: realPnrForm.train_no,
                            exact_fare: Number(realPnrForm.exact_fare || 0),
                            berth_status: realPnrForm.berth_status || 'CNF',
                            send_ticket_email: emailReceipt,
                          })
                        )
                      }}
                      className="grid gap-2 border-t border-white/10 pt-3 sm:grid-cols-5"
                    >
                      <input
                        required
                        maxLength={10}
                        value={realPnrForm.pnr}
                        onChange={(e) => setRealPnrForm({ ...realPnrForm, pnr: e.target.value })}
                        placeholder="Real 10-digit PNR"
                        className="rounded-lg border border-line bg-[#11120f] px-3 py-1.5 text-xs text-white outline-none focus:border-lime"
                      />
                      <input
                        value={realPnrForm.train_no}
                        onChange={(e) => setRealPnrForm({ ...realPnrForm, train_no: e.target.value })}
                        placeholder="Train No (e.g. 12056)"
                        className="rounded-lg border border-line bg-[#11120f] px-3 py-1.5 text-xs text-white outline-none focus:border-lime"
                      />
                      <input
                        type="number"
                        step="0.01"
                        value={realPnrForm.exact_fare}
                        onChange={(e) => setRealPnrForm({ ...realPnrForm, exact_fare: e.target.value })}
                        placeholder="Paid Fare (₹)"
                        className="rounded-lg border border-line bg-[#11120f] px-3 py-1.5 text-xs text-white outline-none focus:border-lime"
                      />
                      <input
                        value={realPnrForm.berth_status}
                        onChange={(e) => setRealPnrForm({ ...realPnrForm, berth_status: e.target.value })}
                        placeholder="Berth (CNF/B2/24)"
                        className="rounded-lg border border-line bg-[#11120f] px-3 py-1.5 text-xs text-white outline-none focus:border-lime"
                      />
                      <button
                        type="submit"
                        disabled={busy}
                        className="rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-bold text-[#0e1510] hover:brightness-105"
                      >
                        Save Real PNR
                      </button>
                    </form>
                  </div>
                )}

              {/* Human-Only CAPTCHA Handoff Card */}
              {activeBooking.status === 'CAPTCHA_HANDOFF' && (
                <div className="rounded-xl border-2 border-orange-400/40 bg-[#1d1711] p-5 space-y-3">
                  <div className="flex items-start gap-3">
                    <ShieldAlert size={20} className="mt-0.5 shrink-0 text-orange-300" />
                    <div className="flex-1">
                      <h3 className="text-sm font-bold text-orange-200">
                        Human CAPTCHA Verification Required
                      </h3>
                      <p className="mt-1 text-xs leading-5 text-[#dfd6cc]">
                        Manifest auto-filled on <strong>{activeBooking.selected_train?.train_no}</strong> ({activeBooking.selected_train?.train_name}). Automated CAPTCHA solving or bypassing is disabled by security policy — complete the verification directly and click below to continue to governed payment.
                      </p>
                      <button
                        onClick={() => runStep(() => api.confirmRailwayCaptcha(activeBooking.booking_id))}
                        disabled={busy}
                        className="mt-3 inline-flex items-center gap-1.5 rounded-xl bg-lime px-4 py-2 text-xs font-bold text-[#141512] hover:brightness-105"
                      >
                        <Check size={14} /> I Have Completed CAPTCHA Verification
                      </button>
                    </div>
                  </div>
                </div>
              )}

              {/* Mode A Governed Payment Confirmation Card (90s Window) */}
              {activeBooking.status === 'PAYMENT_PENDING' && payReq && (
                <div className="rounded-xl border-2 border-yellow-400/40 bg-[#1c1b11] p-5 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="flex items-center gap-2 text-sm font-bold text-yellow-300">
                      <CreditCard size={16} />
                      Mode A Payment Authorization Required
                    </span>
                    <span className="rounded-full bg-yellow-500/20 px-3 py-0.5 font-mono text-xs font-bold text-yellow-200">
                      {remainingSec}s remaining (90s limit)
                    </span>
                  </div>
                  <div className="grid gap-2 rounded-lg bg-[#11120f] p-3 text-xs sm:grid-cols-2">
                    <div><span className="text-[#888]">Train:</span> <strong>{payReq.train_no} {payReq.train_name}</strong></div>
                    <div><span className="text-[#888]">Route:</span> <strong>{payReq.route}</strong></div>
                    <div><span className="text-[#888]">Class / Berth:</span> <strong>{payReq.travel_class} · {payReq.berth_status}</strong></div>
                    <div><span className="text-[#888]">Exact Fare:</span> <strong className="text-lime">₹{payReq.exact_fare}</strong></div>
                    <div className="sm:col-span-2 font-mono text-[11px] text-[#9c9d95]">
                      UPI Ref: {payReq.upi_link}
                    </div>
                  </div>
                  <label className="flex cursor-pointer items-center gap-2 text-[11px] text-[#c7c7bf]">
                    <input
                      type="checkbox"
                      checked={emailReceipt}
                      onChange={(e) => setEmailReceipt(e.target.checked)}
                      className="h-3.5 w-3.5 rounded border-line bg-[#1b1c19]"
                    />
                    Email confirmed ticket summary to signed-in user after authorization
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <button
                      onClick={() =>
                        runStep(() =>
                          api.authorizeRailwayPayment(activeBooking.booking_id, true, emailReceipt)
                        )
                      }
                      disabled={busy || remainingSec === 0}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-lime px-4 py-2 text-xs font-bold text-[#141512] hover:brightness-105 disabled:opacity-50"
                    >
                      <CheckCircle2 size={14} /> Confirm & Pay ₹{payReq.exact_fare}
                    </button>
                    <button
                      onClick={() =>
                        runStep(() =>
                          api.authorizeRailwayPayment(activeBooking.booking_id, false, false)
                        )
                      }
                      disabled={busy}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-red-500/40 bg-red-950/20 px-4 py-2 text-xs font-semibold text-red-300"
                    >
                      <XCircle size={14} /> Decline Payment
                    </button>
                  </div>
                </div>
              )}

              {/* Confirmed Ticket Summary */}
              {activeBooking.status === 'CONFIRMED' && activeBooking.ticket_summary && (
                <div className="rounded-xl border border-emerald-500/35 bg-emerald-950/20 p-5 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="flex items-center gap-2 text-sm font-bold text-emerald-300">
                      <Ticket size={16} />
                      Ticket Confirmed — PNR {activeBooking.pnr}
                    </span>
                    <span className="font-mono text-xs text-lime">
                      Paid ₹{activeBooking.ticket_summary.fare}
                    </span>
                  </div>
                  <div className="space-y-1.5 text-xs text-[#dce5dc]">
                    <div>
                      <strong>{activeBooking.ticket_summary.train}</strong> ({activeBooking.ticket_summary.departure} → {activeBooking.ticket_summary.arrival})
                    </div>
                    {activeBooking.ticket_summary.passengers?.map((p, i) => (
                      <div key={i} className="font-mono text-[11px] text-emerald-200">
                        • {p.name} ({p.age}/{p.gender}) — {p.status}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Guardrail / Fallback Routing Notes */}
              {activeBooking.notes?.length > 0 && (
                <div className="rounded-xl border border-line bg-[#171815] p-4 space-y-1">
                  <div className="text-[10px] font-bold uppercase tracking-[.14em] text-[#9b9c94]">
                    Planner / Critic Notes & Fallback Routing
                  </div>
                  {activeBooking.notes.map((n, i) => (
                    <div key={i} className="text-xs text-[#d6d6cf]">• {n}</div>
                  ))}
                </div>
              )}

              {/* State Transition Audit Trail */}
              <div className="rounded-xl border border-line bg-[#11120f] p-4">
                <div className="mb-2 flex items-center gap-2 text-xs font-bold text-white">
                  <ShieldCheck size={14} className="text-lime" />
                  Audit Transitions
                </div>
                <div className="space-y-1.5 font-mono text-[11px]">
                  {(activeBooking.audit_events || []).map((ev, idx) => (
                    <div key={idx} className="flex flex-wrap items-center gap-2 text-[#b8b9b0]">
                      <span className="text-lime">{ev.state}</span>
                      <span className="text-[#555]">|</span>
                      <span>{ev.detail}</span>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
