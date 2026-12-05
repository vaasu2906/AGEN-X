import { useState } from 'react'
import { FileText, Image as ImageIcon, Loader2, Paperclip, X } from 'lucide-react'
import api from '../../lib/api'

function formatSize(bytes) {
  const n = Number(bytes || 0)
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}

export default function AttachmentPicker({
  attachments = [],
  onChange,
  compact = false,
  label = 'Attach any file or image',
}) {
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState('')

  async function handleFiles(event) {
    const files = Array.from(event.target.files || [])
    event.target.value = ''
    if (!files.length) return
    setUploading(true)
    setUploadError('')
    try {
      const uploaded = []
      for (const file of files) {
        const res = await api.uploadEmailAttachment(file)
        const isImage = Boolean(res.is_image || (file.type && file.type.startsWith('image/')))
        uploaded.push({
          attachment_id: res.attachment_id,
          filename: res.filename || file.name,
          content_type: res.content_type || file.type || 'application/octet-stream',
          size_bytes: res.size_bytes ?? file.size,
          is_image: isImage,
          previewUrl: isImage ? URL.createObjectURL(file) : null,
        })
      }
      onChange?.([...(attachments || []), ...uploaded])
    } catch (err) {
      setUploadError(err?.message || 'Failed to upload attachment.')
    } finally {
      setUploading(false)
    }
  }

  async function removeAttachment(idx) {
    const target = attachments[idx]
    const next = attachments.filter((_, i) => i !== idx)
    onChange?.(next)
    if (target?.previewUrl) {
      try {
        URL.revokeObjectURL(target.previewUrl)
      } catch {
        /* ignore */
      }
    }
    if (target?.attachment_id) {
      try {
        await api.deleteEmailAttachment(target.attachment_id)
      } catch {
        /* ignore cleanup errors */
      }
    }
  }

  return (
    <div className={compact ? '' : 'space-y-2'}>
      <div className="flex flex-wrap items-center gap-2">
        <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-line bg-[#141512] px-2.5 py-1.5 text-[11px] font-medium text-[#d4d5cd] transition hover:border-lime/40 hover:text-lime">
          {uploading ? <Loader2 size={13} className="animate-spin" /> : <Paperclip size={13} />}
          <span>{uploading ? 'Uploading...' : label}</span>
          <input
            type="file"
            multiple
            accept="*/*"
            disabled={uploading}
            onChange={handleFiles}
            className="hidden"
          />
        </label>
        {attachments.length > 0 && (
          <span className="text-[10px] text-[#8f9087]">
            {attachments.length} file{attachments.length === 1 ? '' : 's'} attached
          </span>
        )}
      </div>

      {uploadError && <p className="text-[11px] text-red-300">{uploadError}</p>}

      {attachments.length > 0 && (
        <div className="flex flex-wrap gap-2 pt-1">
          {attachments.map((att, idx) => {
            const isImg = Boolean(
              att.is_image || (att.content_type && att.content_type.startsWith('image/')),
            )
            return (
              <div
                key={att.attachment_id || `${att.filename}-${idx}`}
                className="flex items-center gap-2 rounded-lg border border-line bg-[#171815] px-2 py-1.5 text-[11px] text-[#e6e6de]"
              >
                {isImg && att.previewUrl ? (
                  <img
                    src={att.previewUrl}
                    alt={att.filename}
                    className="h-6 w-6 rounded object-cover"
                  />
                ) : isImg ? (
                  <ImageIcon size={14} className="shrink-0 text-lime" />
                ) : (
                  <FileText size={14} className="shrink-0 text-[#9c9d96]" />
                )}
                <div className="max-w-[160px]">
                  <p className="truncate font-medium">{att.filename}</p>
                  {att.size_bytes != null && (
                    <p className="text-[9px] text-[#7a7b73]">{formatSize(att.size_bytes)}</p>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => removeAttachment(idx)}
                  aria-label={`Remove ${att.filename}`}
                  className="rounded p-0.5 text-[#888981] hover:bg-white/[.08] hover:text-red-300"
                >
                  <X size={12} />
                </button>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
