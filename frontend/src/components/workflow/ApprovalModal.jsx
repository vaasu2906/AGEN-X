import { useEffect, useState } from 'react'
import { Mail, ShieldAlert } from 'lucide-react'
import { useAuth } from '../../context/AuthContext'
import AttachmentPicker from '../common/AttachmentPicker'
import Button from '../common/Button'
import Modal from '../common/Modal'
import StatusBadge from '../common/StatusBadge'

export default function ApprovalModal({
  step,
  pendingEmail,
  open,
  loading = false,
  error = '',
  onApprove,
  onReject,
}) {
  const { user } = useAuth()
  const isEmailReview = Boolean(pendingEmail) || step?.tool === 'email'
  const [to, setTo] = useState('')
  const [subject, setSubject] = useState('')
  const [body, setBody] = useState('')
  const [attachments, setAttachments] = useState([])

  useEffect(() => {
    if (!open) return
    const src = pendingEmail || step?.toolArgs || {}
    setTo(String(src.to || user?.email || ''))
    setSubject(String(src.subject || ''))
    setBody(String(src.body || ''))
    setAttachments(Array.isArray(src.attachments) ? src.attachments : [])
  }, [open, pendingEmail, step, user?.email])

  return (
    <Modal open={open} title={isEmailReview ? 'Review & Approve Email Draft' : 'Review this action'} dismissible={false}>
      {(step || pendingEmail) && (
        <>
          <div className="mb-4 flex items-center gap-3 rounded-xl border border-amber-300/20 bg-amber-300/[.05] p-4">
            <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-amber-300/10 text-amber-200">
              {isEmailReview ? <Mail size={19} /> : <ShieldAlert size={19} />}
            </span>
            <div>
              <p className="text-sm font-semibold text-[#f2eee2]">
                {isEmailReview ? 'Approve email draft before sending' : 'Your approval is required'}
              </p>
              <p className="mt-0.5 text-xs text-[#aaa59a]">
                {isEmailReview
                  ? 'Review or edit the recipient, subject, and formatted message below. Nothing is sent until you approve.'
                  : 'This step can make changes outside this workflow.'}
              </p>
            </div>
          </div>

          {isEmailReview ? (
            <div className="space-y-3 rounded-xl border border-line bg-[#11120f] p-4">
              <div className="flex items-center justify-between">
                <span className="text-[10px] font-bold tracking-widest text-[#85867f]">EMAIL DRAFT PREVIEW</span>
                <StatusBadge status="HIGH" />
              </div>
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#9c9d96]">To</label>
                <input
                  type="email"
                  value={to}
                  onChange={(e) => setTo(e.target.value)}
                  className="w-full rounded-lg border border-line bg-[#171815] px-3 py-2 text-xs text-[#efefe9] outline-none focus:border-lime/50"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#9c9d96]">Subject</label>
                <input
                  type="text"
                  value={subject}
                  onChange={(e) => setSubject(e.target.value)}
                  className="w-full rounded-lg border border-line bg-[#171815] px-3 py-2 text-xs font-medium text-[#efefe9] outline-none focus:border-lime/50"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#9c9d96]">Body</label>
                <textarea
                  rows={6}
                  value={body}
                  onChange={(e) => setBody(e.target.value)}
                  className="w-full resize-y rounded-lg border border-line bg-[#171815] px-3 py-2 text-xs leading-relaxed text-[#ecece5] outline-none focus:border-lime/50"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] font-medium text-[#9c9d96]">Attachments (Files &amp; Images)</label>
                <AttachmentPicker
                  attachments={attachments}
                  onChange={setAttachments}
                  label="Add file or image"
                />
              </div>
            </div>
          ) : (
            <div className="rounded-xl border border-line bg-[#11120f] p-4">
              <div className="mb-3 flex items-center justify-between">
                <span className="text-[10px] font-bold tracking-widest text-[#85867f]">ACTION PREVIEW</span>
                <StatusBadge status="HIGH" />
              </div>
              <p className="mb-2 text-sm font-medium text-white">{step.description}</p>
              <p className="text-xs leading-5 text-[#969790]">
                Agent <span className="text-[#d3d3cc]">{step.role}</span> will use{' '}
                <span className="text-[#d3d3cc]">{step.tool}</span> to complete this action.
              </p>
            </div>
          )}

          {error && (
            <p role="alert" className="mt-3 text-xs text-red-300">
              {error}
            </p>
          )}

          <div className="mt-5 flex gap-3">
            <Button variant="danger" className="flex-1" disabled={loading} onClick={onReject}>
              Reject &amp; Cancel
            </Button>
            <Button
              className="flex-1"
              loading={loading}
              onClick={() => onApprove(isEmailReview ? { to, subject, body, attachments } : undefined)}
            >
              {isEmailReview ? 'Approve & Send Email' : 'Approve action'}
            </Button>
          </div>
          <p className="mt-3 text-center text-[10px] text-[#73746d]">The workflow will pause until you choose an action.</p>
        </>
      )}
    </Modal>
  )
}
